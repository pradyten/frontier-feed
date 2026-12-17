"""Run log helpers (plan section 1): counts, cost, tokens and failures only.

Two layers keep card text, the reader profile and gestures out of the Actions log (CLAUDE.md):

1. **`safe()`** filters what the job writes to the run log and prints as its summary: numbers,
   booleans and identifier-like strings (no spaces, at most 64 characters: stage names, counters,
   error class names, dates) pass; any other string, and any value under a key that names content
   (`CONTENT_KEYS`), becomes "[redacted]". A sentence can't pass, so card text can't either.
2. **`Guard`** wraps stdout and stderr for the whole run (prints, logging, tracebacks). Content
   registered with `protect()` (the reader profile at start; cards and gestures by the stages that
   read them) is matched by word runs, and a line that contains any of it is replaced. This
   catches what a stage prints by mistake.

Neither layer is a reason to print content: stages log counts.
"""

from __future__ import annotations

import io
import re
import sys
from pathlib import Path

import yaml

REDACTED = "[redacted]"
_IDENT = re.compile(r"^[A-Za-z0-9_.:@+\-/=]{1,64}$")
# Keys whose values are content, whatever they look like (card slides, paper text, profile, gestures)
CONTENT_KEYS = frozenset({
    "slides", "headline", "line", "idea", "how", "result", "text", "body", "abstract", "title",
    "claims_note", "quote", "summary", "profile", "reader", "interests", "gestures", "gesture",
    "events_raw", "saves", "collections", "concepts", "background", "excerpt", "message",
})
_MAX_ITEMS = 200


def safe(value, _depth: int = 0):
    """A copy of `value` holding only numbers, booleans, None and identifier-like strings."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        return value if _IDENT.match(value) else REDACTED
    if _depth >= 6:
        return REDACTED
    if isinstance(value, dict):
        out = {}
        for k, v in list(value.items())[:_MAX_ITEMS]:
            key = str(k)
            if not _IDENT.match(key):
                out[REDACTED] = REDACTED
                continue
            out[key] = REDACTED if key.lower() in CONTENT_KEYS else safe(v, _depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        return [safe(v, _depth + 1) for v in list(value)[:_MAX_ITEMS]]
    return REDACTED


def night_record(night: dict) -> dict:
    """One run-log record for a closed night: per stage its status, failures, error class and
    counts (cost and tokens among them), plus totals. Everything through `safe()`."""
    stages, usd, tokens = {}, 0.0, {"input": 0, "output": 0}
    for st in night.get("stages", []):
        c = st.get("counts") or {}
        usd += float(c.get("usd") or 0)
        tokens["input"] += int(c.get("input_tokens") or 0)
        tokens["output"] += int(c.get("output_tokens") or 0)
        stages[st["name"]] = {"status": st.get("status"), "failures": st.get("failures", 0),
                              "last_error": st.get("last_error"), "counts": c}
    pub = night.get("published") or {}
    return safe({"kind": "night", "night": night.get("night"), "close_reason": night.get("close_reason"),
                 "dry_run": bool(night.get("dry_run")), "cards": pub.get("cards"),
                 "usd": round(usd, 4), "tokens": tokens, "stages": stages})


def summary_line(rec: dict) -> str:
    """The Actions-log line for a closed night: counts only, from a `night_record`."""
    parts = [f"night {rec['night']} closed={rec['close_reason']}", f"cards={rec['cards']}",
             f"usd={rec['usd']}", f"tokens_in={rec['tokens']['input']}", f"tokens_out={rec['tokens']['output']}"]
    for name, s in rec["stages"].items():
        bit = f"{name}={s['status']}"
        if s.get("failures"):
            bit += f"/failures={s['failures']}/{s.get('last_error')}"
        parts.append(bit)
    return " ".join(parts)


# ---- the output guard ----------------------------------------------------------------------
_WORD = re.compile(r"[a-z0-9]+")
_N = 4                                  # a run of 4 protected words in a row is a match
_MIN_SHORT = 12                         # shorter protected strings match whole (normalised)


def _words(s: str) -> list[str]:
    return _WORD.findall(s.lower())


class _Protected:
    def __init__(self):
        self.grams: set[tuple[str, ...]] = set()
        self.phrases: set[str] = set()

    def add_text(self, s: str) -> None:
        w = _words(s)
        if len(w) >= _N:
            self.grams.update(tuple(w[i:i + _N]) for i in range(len(w) - _N + 1))
        elif len(" ".join(w)) >= _MIN_SHORT:
            self.phrases.add(" ".join(w))

    def hit(self, line: str) -> bool:
        w = _words(line)
        if any(tuple(w[i:i + _N]) in self.grams for i in range(len(w) - _N + 1)):
            return True
        if self.phrases:
            joined = " " + " ".join(w) + " "
            return any(f" {p} " in joined for p in self.phrases)
        return False


_protected = _Protected()


def scrub(text: str) -> str:
    """`text`, or "[redacted]" if it holds registered content (run-log events, stage notes)."""
    return REDACTED if _protected.hit(text) else text


def protect(obj) -> None:
    """Register content that must never reach the log: every string in `obj` (a card, the
    profile, gesture records), walked recursively."""
    if isinstance(obj, str):
        _protected.add_text(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            protect(v)
    elif isinstance(obj, (list, tuple, set)):
        for v in obj:
            protect(v)


def protect_profile(path: Path) -> bool:
    """Register the reader profile (a gitignored YAML) if it exists. True if it was found."""
    if not path.exists():
        return False
    try:
        protect(yaml.safe_load(path.read_text(encoding="utf-8")))
    except Exception:                       # noqa: BLE001 - an unreadable profile is logged by name only
        print("reader profile unreadable; not registered", file=sys.stderr)
        return False
    return True


def reset() -> None:
    """Forget registered content (tests)."""
    global _protected
    _protected = _Protected()


class _Filtered(io.TextIOBase):
    """A text stream that passes whole lines through, replacing any that hold protected content."""

    def __init__(self, inner):
        self.inner, self.buf = inner, ""

    def writable(self) -> bool:
        return True

    @property
    def encoding(self):                     # some libraries read these off sys.stdout
        return getattr(self.inner, "encoding", "utf-8")

    def isatty(self) -> bool:
        return False

    def fileno(self) -> int:
        return self.inner.fileno()

    def write(self, s: str) -> int:
        self.buf += s
        while "\n" in self.buf:
            line, self.buf = self.buf.split("\n", 1)
            self.inner.write(self._clean(line) + "\n")
        return len(s)

    def flush(self) -> None:
        if self.buf:
            self.inner.write(self._clean(self.buf))
            self.buf = ""
        self.inner.flush()

    @staticmethod
    def _clean(line: str) -> str:
        return "[redacted: line held protected content]" if _protected.hit(line) else line


class Guard:
    """`with Guard():` filters sys.stdout and sys.stderr for the block."""

    def __enter__(self):
        self.out, self.err = sys.stdout, sys.stderr
        sys.stdout, sys.stderr = _Filtered(self.out), _Filtered(self.err)
        return self

    def __exit__(self, *exc):
        for f in (sys.stdout, sys.stderr):
            try:
                f.flush()
            except Exception:               # noqa: BLE001
                pass
        sys.stdout, sys.stderr = self.out, self.err
        return False
