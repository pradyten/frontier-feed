#!/usr/bin/env python3
"""Enforce the repo's hard rules (docs/how-we-work.md section 9, CLAUDE.md privacy rules).

Blocks:
  - files that must never be committed (personal config, keys, paper text, cards, eval outputs),
    even when added with `git add -f`;
  - added lines that look like a secret (API keys, tokens, private keys);
  - (PR mode) a change to prompts/*.txt without an "## Eval summary" section in the PR description.

Modes:
  python scripts/check_staged.py                 the staged changes (git pre-commit hook)
  python scripts/check_staged.py --claude-hook   Claude Code PreToolUse hook on `git commit`
                                                 (reads the hook JSON on stdin; exit 2 blocks)
  python scripts/check_staged.py --range A..B    every commit in A..B, one by one (CI)
  python scripts/check_staged.py --range A..B --pr-body FILE   also the prompt rule (CI, PRs)

Standard library only, so it runs in any hook without installing anything. It never prints the
content of a line it flags, only the file, line number and the kind of secret.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shlex
import subprocess
import sys

# Paths that must never be committed (mirror of .gitignore's "never commit" sections, kept here
# so `git add -f` can't get round them). Matched against the repo-relative path and the file name.
FORBIDDEN = [
    "config/*.local.*", "*.local.yaml", "*.local.yml", "*.local.json",
    ".env", ".env.*", "*.key", "*.pem", "*.jks", "*.keystore", "local.properties",
    ".claude/settings.local.json",
    "eval/out/*", "eval/papers/*", "eval/labels/*", "eval/commentary/*", "backend/spikes/out/*",
    "data/*",                                    # app data lives in the top-level data/ only
    "texts/*", "*/texts/*",
    "cards.json", "*/cards.json", "cards.html", "*/cards.html", "state.json", "*/state.json",
    # scheduler Worker's local config: the schedule and the private repo's name
    "scheduler/wrangler.toml", "scheduler/wrangler.json", "scheduler/wrangler.jsonc", ".dev.vars",
]
# Example files are meant to be committed.
ALLOWED = ["*.example.*", "*.example", ".env.example"]

SECRETS = [
    ("Anthropic API key", re.compile(r"sk-ant-[A-Za-z0-9_\-]{20,}")),
    ("OpenAI-style API key", re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9]{32,}")),
    ("GitHub token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("AWS access key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("Google API key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("Slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9\-]{10,}")),
    ("private key", re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----")),
    # KEY/TOKEN/SECRET/PASSWORD assigned a literal value (not an env lookup or a placeholder)
    ("hard-coded credential", re.compile(
        r"\b[A-Z0-9_]*(?:API_KEY|_TOKEN|_SECRET|PASSWORD)\b\s*[:=]\s*[\"']?(?![\"']?\s*$)"
        r"(?!\$|<|\{|your|xxx|changeme|example|os\.|None|null|\"\"|'')[A-Za-z0-9_\-/+=.]{16,}")),
]
# This file and its tests contain the patterns on purpose.
SECRET_SCAN_SKIP = ["scripts/check_staged.py", "backend/tests/test_check_staged.py"]

PROMPT_FILES = "prompts/*.txt"
# An "Eval summary" heading followed by some text before the next heading.
EVAL_SUMMARY = re.compile(r"^#{1,6}[ \t]*Eval summary\b[^\n]*\n(?:[ \t]*\n)*[ \t]*(?!#)\S", re.I | re.M)
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def _git(*args: str, cwd: str | None = None) -> str:
    return subprocess.run(["git", "-c", "core.quotePath=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True, encoding="utf-8", errors="replace").stdout


def forbidden(path: str) -> bool:
    p = path.replace("\\", "/")
    base = p.rsplit("/", 1)[-1]
    if any(fnmatch.fnmatchcase(base, a) for a in ALLOWED):
        return False
    return any(fnmatch.fnmatchcase(p, pat) or fnmatch.fnmatchcase(base, pat) for pat in FORBIDDEN)


def secrets_in(added: dict[str, list[tuple[int, str]]]) -> list[str]:
    out = []
    for path, lines in added.items():
        if path.replace("\\", "/") in SECRET_SCAN_SKIP:
            continue
        for n, line in lines:
            for kind, rx in SECRETS:
                if rx.search(line):
                    out.append(f"{path}:{n}: possible {kind}")
                    break
    return out


def _unquote(path: str) -> str:
    """Diff header path -> plain path (git quotes names with unusual characters, C-style)."""
    path = path.rstrip("\t")
    if path.startswith('"') and path.endswith('"'):
        path = path[1:-1].encode("latin-1", "backslashreplace").decode("unicode_escape") \
            .encode("latin-1").decode("utf-8", "replace")
    return path


def added_lines(diff: str) -> dict[str, list[tuple[int, str]]]:
    """Parse `git diff -U0` output into {path: [(new line number, text), ...]} for added lines."""
    out: dict[str, list[tuple[int, str]]] = {}
    path, n = None, 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            raw = _unquote(line[4:])
            path = None if raw == "/dev/null" else raw.removeprefix("b/")
            if path:
                out.setdefault(path, [])
        elif line.startswith("@@"):
            m = re.search(r"\+(\d+)", line)
            n = int(m.group(1)) if m else 0
        elif line.startswith("+") and path is not None:
            out[path].append((n, line[1:]))
            n += 1
    return out


def check(paths: list[str], diff: str) -> list[str]:
    problems = [f"{p}: this kind of file must never be committed (CLAUDE.md privacy rules)"
                for p in paths if forbidden(p)]
    return problems + secrets_in(added_lines(diff))


def _names(*args: str, cwd: str | None = None) -> list[str]:
    return [p for p in _git(*args, "-z", cwd=cwd).split("\0") if p]


def staged(cwd: str | None = None) -> list[str]:
    paths = _names("diff", "--cached", "--name-only", "--diff-filter=ACMR", cwd=cwd)
    diff = _git("diff", "--cached", "-U0", "--no-color", "--diff-filter=ACMR", cwd=cwd)
    return check(paths, diff)


def working_tree(cwd: str | None = None) -> list[str]:
    """What a `git add -A` / `git commit -a` could commit: staged and unstaged changes to tracked
    files, plus untracked files that aren't ignored (read whole)."""
    problems = staged(cwd)
    paths = _names("diff", "--name-only", "--diff-filter=ACMR", cwd=cwd)
    problems += check(paths, _git("diff", "-U0", "--no-color", "--diff-filter=ACMR", cwd=cwd))
    root = _git("rev-parse", "--show-toplevel", cwd=cwd).strip()
    untracked = _names("ls-files", "--others", "--exclude-standard", "--full-name", ":/", cwd=cwd)
    added = {}
    for p in untracked:
        try:
            with open(os.path.join(root, p), encoding="utf-8", errors="replace") as f:
                added[p] = list(enumerate(f.read().splitlines(), 1))
        except OSError:
            continue
    problems += check(untracked, "") + secrets_in(added)
    return list(dict.fromkeys(problems))


def commits(rng: str, cwd: str | None = None) -> list[str]:
    """Commits in the range, oldest first. A...B is read as A..B: the commits B adds, not also
    the base's newer commits."""
    return [c for c in _git("rev-list", "--reverse", rng.replace("...", ".."), cwd=cwd).split() if c]


def in_range(rng: str, cwd: str | None = None) -> tuple[list[str], list[str]]:
    """Check every commit in the range against its first parent (so a file added in one commit and
    deleted in a later one is still caught: it stays in the history). Returns (problems, paths
    changed in the range overall)."""
    problems = []
    for c in commits(rng, cwd):
        parents = _git("rev-list", "--parents", "-n", "1", c, cwd=cwd).split()[1:]
        parent = parents[0] if parents else EMPTY_TREE
        paths = _names("diff", "--name-only", "--diff-filter=ACMR", parent, c, cwd=cwd)
        diff = _git("diff", "-U0", "--no-color", "--diff-filter=ACMR", parent, c, cwd=cwd)
        problems += [f"{c[:8]} {p}" for p in check(paths, diff)]
    net = rng.replace("...", "..").split("..")
    paths = _names("diff", "--name-only", "--diff-filter=ACMR", f"{net[0]}...{net[1]}", cwd=cwd) if len(net) == 2 else []
    return list(dict.fromkeys(problems)), paths


def prompt_rule(paths: list[str], pr_body: str) -> list[str]:
    changed = [p for p in paths if fnmatch.fnmatchcase(p, PROMPT_FILES)]
    if changed and not EVAL_SUMMARY.search((pr_body or "").replace("\r\n", "\n")):
        return [f"{', '.join(changed)}: a prompts/ change needs an '## Eval summary' section in the PR "
                "description (card prompts: the card eval on the dev set; other prompts: the eval named "
                "in their issue). See CLAUDE.md, Testing."]
    return []


# ---- Claude Code hook ------------------------------------------------------------------------
SEPARATORS = {"&&", "||", ";", "|", "&", "\n"}
VALUE_FLAGS = {"-m", "-F", "-C", "-c", "-t", "--message", "--file", "--author", "--date",
               "--reuse-message", "--reedit-message", "--template", "--fixup", "--squash", "--trailer",
               "--cleanup", "--pathspec-from-file"}
SHORT_WITH_VALUE = "mFCctu"      # in a short-flag cluster, the rest of the word is this flag's value


def _words(cmd: str) -> list[str]:
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=";&|\n")
        lex.whitespace = " \t\r"                  # newlines separate commands, as in the shell
        lex.whitespace_split = True
        return list(lex)
    except ValueError:
        return cmd.split()


def _segments(words: list[str]) -> list[list[str]]:
    segs, cur = [], []
    for w in words:
        if w in SEPARATORS or set(w) <= set(";&|\n"):
            segs.append(cur)
            cur = []
        else:
            cur.append(w)
    return segs + [cur]


def _git_sub(seg: list[str]) -> tuple[str | None, list[str]]:
    """('commit', its args) for `git [global options] commit ...`; (None, []) otherwise."""
    if not seg or os.path.basename(seg[0]) not in ("git", "git.exe"):
        return None, []
    i = 1
    while i < len(seg) and seg[i].startswith("-"):
        i += 2 if seg[i] in ("-C", "-c", "--git-dir", "--work-tree", "--namespace") else 1
    return (seg[i], seg[i + 1:]) if i < len(seg) else (None, [])


def commit_flags(cmd: str) -> dict:
    """What the `git commit` calls in a shell command do: skip hooks (--no-verify, any unambiguous
    prefix of it, or -n), or stage files at commit time (-a, --all, --include/--only, paths).
    Also whether the command runs `git add` (which stages after a PreToolUse hook has run)."""
    out = {"skips_hooks": False, "stages": False, "adds": False}
    for seg in _segments(_words(cmd)):
        sub, args = _git_sub(seg)
        if sub == "add":
            out["adds"] = True
        if sub != "commit":
            continue
        j = 0
        while j < len(args):
            w = args[j]
            if w == "--":
                out["stages"] |= j + 1 < len(args)
                break
            if w.startswith("--"):
                name = w.split("=", 1)[0]
                if len(name) >= len("--no-veri") and "--no-verify".startswith(name):
                    out["skips_hooks"] = True
                if name in ("--all", "--include", "--only") or (len(name) >= 4 and "--all".startswith(name)):
                    out["stages"] = True
                j += 2 if name in VALUE_FLAGS and "=" not in w else 1
                continue
            if re.fullmatch(r"-[a-zA-Z]+", w):
                flags = w[1:]
                cut = min((flags.index(c) for c in SHORT_WITH_VALUE if c in flags), default=len(flags))
                own = flags[:cut + 1] if cut < len(flags) else flags
                out["skips_hooks"] |= "n" in own
                out["stages"] |= "a" in own or "i" in own or "o" in own
                takes_next = cut < len(flags) and cut == len(flags) - 1 and flags[cut] != "u"
                j += 2 if takes_next else 1
                continue
            out["stages"] = True          # a path: `git commit <paths>` stages them at commit time
            j += 1
    return out


def skips_hooks(cmd: str) -> bool:
    return commit_flags(cmd)["skips_hooks"]


def claude_hook(stdin: str) -> int:
    """Claude Code PreToolUse hook for `git commit`: exit 2 blocks the call, stderr goes to Claude.
    It runs before the whole command, so when the command also stages files (`git add ... &&
    git commit`, `commit -a`, `commit <paths>`) the index isn't final yet: then everything a
    commit could pick up is checked (all changes and untracked, non-ignored files)."""
    try:
        data = json.loads(stdin)
    except json.JSONDecodeError:
        return 0
    cmd = (data.get("tool_input") or {}).get("command", "")
    flags = commit_flags(cmd)
    if flags["skips_hooks"]:
        print("Blocked: commits must not skip the repo's hooks (--no-verify / -n).", file=sys.stderr)
        return 2
    cwd = data.get("cwd") or None
    try:
        problems = working_tree(cwd) if flags["adds"] or flags["stages"] else staged(cwd)
    except (subprocess.CalledProcessError, FileNotFoundError):
        return 0                      # not in a git repo: nothing to check
    # `git add -f <path>` of an ignored file: check the named paths too
    for seg in _segments(_words(cmd)):
        sub, args = _git_sub(seg)
        if sub == "add" and any(a in ("-f", "--force") or re.fullmatch(r"-[a-zA-Z]*f[a-zA-Z]*", a) for a in args):
            problems += [f"{a}: this kind of file must never be committed (CLAUDE.md privacy rules)"
                         for a in args if not a.startswith("-") and forbidden(a)]
    if problems:
        print("Blocked by scripts/check_staged.py (hard rules, how-we-work.md, section 9):\n" +
              "\n".join(f"- {p}" for p in dict.fromkeys(problems)) +
              "\nUnstage or delete these, or remove the secret from the file.", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--claude-hook", action="store_true")
    ap.add_argument("--range", help="check every commit in a range, e.g. origin/main..HEAD")
    ap.add_argument("--pr-body", help="file with the PR description (with --range): enforce the prompt rule")
    args = ap.parse_args(argv)
    if args.claude_hook:
        return claude_hook(sys.stdin.read())
    if args.range:
        problems, paths = in_range(args.range)
        if args.pr_body is not None:
            with open(args.pr_body, encoding="utf-8") as f:
                problems += prompt_rule(paths, f.read())
    else:
        problems = staged()
    if problems:
        print("Hard-rule check failed (docs/how-we-work.md, section 9):\n" + "\n".join(f"- {p}" for p in problems),
              file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
