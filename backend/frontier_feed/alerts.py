"""Failure alerts (plan section 9): an issue in the private job repo, deduplicated by title.

Titles and bodies carry counts, stage names and error classes only, never card text, gestures or
the reader profile. In GitHub Actions the issue is opened with the gh CLI and the workflow's own
token (`issues: write`); elsewhere the alert is only printed.

This is the minimal version for #53 (run failures, R2 usage, Actions minutes); #56 extends it.
"""

from __future__ import annotations

import json
import os
import subprocess


def _gh(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["gh", *args], capture_output=True, text=True, timeout=60)


def in_actions() -> bool:
    return os.environ.get("GITHUB_ACTIONS") == "true" and bool(os.environ.get("GH_TOKEN"))


def open_issue(title: str, body: str, labels: tuple[str, ...] = ()) -> str:
    """Open an issue unless an open one has the same title. Returns what happened."""
    if not in_actions():
        print(f"[alert] {title}")
        return "printed"
    found = _gh("issue", "list", "--state", "open", "--search", f'"{title}" in:title', "--json", "title")
    if found.returncode == 0 and any(i["title"] == title for i in json.loads(found.stdout or "[]")):
        return "exists"
    args = ["issue", "create", "--title", title, "--body", body]
    for label in labels:
        args += ["--label", label]
    r = _gh(*args)
    if r.returncode != 0 and labels:            # the label may not exist in the repo yet
        r = _gh("issue", "create", "--title", title, "--body", body)
    print(f"[alert] {title} ({'issue opened' if r.returncode == 0 else 'issue failed'})")
    return "opened" if r.returncode == 0 else "failed"


def close_issues(prefix: str, comment: str) -> int:
    """Close open issues whose title starts with prefix (the next good run clears its alerts)."""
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
