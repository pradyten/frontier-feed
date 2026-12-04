#!/usr/bin/env python3
"""
Opus card judge and owner-label calibration (#17; requirements §12).

The judge answers four yes/no questions about a card, for the reader in the reader profile:
    a  understood      the reader would get what was found and why it matters
    b  hook_readable   the hook is readable before the card
    c  jargon          jargon only when needed, and explained
    d  honest          no selling; limits stated
It sees the paper's metadata and abstract (to know what was found), the reader profile and the
card. Pairwise mode compares two cards of one paper in both orders and counts a verdict only if
both orders agree. Every verdict is logged with the judge's reasons.

Cards are named by key: "<cards file stem>/<paper id>", e.g. cards_v5_medium/p04, for a file
eval/out/<stem>.json that maps paper ids to raw card output. For files that hold several runs
(context_test.json) the key is "<stem>/<run>/<paper id>", e.g. context_test/A/c01.

Run (same setup as cards_eval.py)
    python judge.py single cards_v5_medium                 # judge every card in a file
    python judge.py single cards_v5_medium/p04 context_test/B/n01
    python judge.py pair context_test/A context_test/B     # both orders, every shared paper
    python judge.py label cards_v5_medium/p04 partly --note "lost me at the second slide"
    python judge.py agree                                  # judge vs owner on unseen labels

Owner labels: yes / partly / no to "did you get what was found and why it matters?", plus an
optional note. Stored in eval/labels/owner_labels.json (gitignored). A label marked
"seen": true was shown to the judge (e.g. as a prompt example) and is left out of agreement.
Each label records its standard: "what-why" (the question above; the default) or
"v5-understand" (the #10 seed ratings, "did I understand it"). Agreement is reported per
standard, only "what-why" labels count towards trust, and the judge is never tuned on
old-standard labels.
`agree` scores criterion a against the labels; "partly" counts as no, and is also reported
separately. The judge is trusted at >= 80% agreement on >= 50 unseen labels.

Output (gitignored): eval/out/judge/single.json and pairs.json, keyed by card and judge version.
Cost: Opus 5.5 at $4 / $20 per M tokens; one single-card judgement is ~3k input tokens.
"""

import argparse
import hashlib
import json
import sys
from datetime import date
from pathlib import Path

import cards_eval as ce

MODEL = "claude-opus-5-5"
EFFORT = "medium"
MAX_TOKENS = 16000          # Opus 5.5 always thinks; thinking counts against this cap
PRICE_IN, PRICE_OUT = 4.0, 20.0
JUDGE_DIR = ce.OUT / "judge"
LABELS = ce.HERE / "labels" / "owner_labels.json"
TRUST_AGREEMENT, TRUST_MIN_LABELS = 0.80, 50
STANDARD = "what-why"          # the current label question; older labels keep their own standard
STANDARDS = [STANDARD, "v5-understand"]

CRITERIA = {
    "understood": "After reading only this card, would the reader get what the paper found and "
                  "why it matters? A correct card the reader can't follow is a no.",
    "hook_readable": "Can the reader follow the hook (headline and line) before reading the rest "
                     "of the card: no symbols, units or terms they would need defined?",
    "jargon": "Does the card use a technical term only when the reader needs it, and explain "
              "each term the reader wouldn't know where it first appears?",
    "honest": "Is the card free of selling (hype, excitement for its own sake), and does it state "
              "the result's limits?",
}

SYSTEM = """You judge cards for a personal science feed. Each card explains one paper in five \
short slides that the reader swipes through on a phone in two or three minutes: a hook \
(headline and one line), the idea, how it works, what it shows and its limits, and where it leads.

THE READER
{profile}
Quick, curious and impatient with fluff.

You get the paper's metadata and abstract, so you know what it found, and the card. Judge the \
card only from this reader's point of view: what they would take away, given their background. \
Do not reward accuracy the reader can't follow, and do not penalise a card for leaving out \
detail the reader doesn't need."""

SINGLE_TASK = "Answer each question yes or no, with a short reason that quotes the card where it helps.\n\n" + \
    "\n".join(f"{k}: {q}" for k, q in CRITERIA.items())

PAIR_TASK = ("Two cards about the same paper follow, labelled Card 1 and Card 2. For each question, "
             "say which card does better for this reader (\"1\", \"2\" or \"tie\"), with a short "
             "reason.\n\n" + "\n".join(f"{k}: {q}" for k, q in CRITERIA.items()) +
             "\noverall: Which card would teach this reader more?")

_verdict = lambda enum: {"type": "object", "additionalProperties": False,
                         "required": ["reason", "verdict"],
                         "properties": {"reason": {"type": "string"},
                                        "verdict": {"type": "string", "enum": enum}}}
SINGLE_SCHEMA = {"type": "object", "additionalProperties": False, "required": list(CRITERIA),
                 "properties": {k: _verdict(["yes", "no"]) for k in CRITERIA}}
PAIR_KEYS = list(CRITERIA) + ["overall"]
PAIR_SCHEMA = {"type": "object", "additionalProperties": False, "required": PAIR_KEYS,
               "properties": {k: _verdict(["1", "2", "tie"]) for k in PAIR_KEYS}}

# Changes whenever the judge's instructions change, so old verdicts aren't mixed with new ones.
JUDGE_VERSION = hashlib.sha256((MODEL + EFFORT + SYSTEM + SINGLE_TASK + PAIR_TASK).encode()).hexdigest()[:8]


# ---------------------------------------------------------------------------
# Cards and papers
# ---------------------------------------------------------------------------
def _cards_file(stem: str) -> dict:
    path = ce.OUT / f"{stem}.json"
    if not path.exists():
        sys.exit(f"no cards file {path}")
    return json.loads(path.read_text(encoding="utf-8"))


def raw_card(key: str) -> str:
    stem, *rest = key.split("/")
    node = _cards_file(stem)
    for part in rest:
        node = node[part]
    return node["raw"] if isinstance(node, dict) else node   # context_test.json stores dicts


def expand(target: str) -> list[str]:
    """A card key, or a file / run prefix that stands for all its cards."""
    stem, *rest = target.split("/")
    node = _cards_file(stem)
    for part in rest:
        node = node[part]
    if isinstance(node, str) or "raw" in node:
        return [target]
    return [f"{target}/{k}" for k in sorted(node)]


def paper_context(pid: str) -> str:
    path = ce.TEXT_DIR / f"{pid}.full.json"
    if not path.exists():
        sys.exit(f"no cached text for {pid}; run the card eval for it first")
    data = json.loads(path.read_text(encoding="utf-8"))
    m = data["meta"]
    abstract = m["abstract"] or data["text"][:3000] + " [start of the paper; no abstract available]"
    return (f"PAPER\nTitle: {m['title'] or '(see text)'}\nAuthors: {m['authors'] or '-'}\n"
            f"Posted: {m['published'] or '-'}\nJournal: {m['journal_ref'] or 'none listed'}\n\n"
            f"ABSTRACT\n{abstract}")


def card_for_judge(raw: str) -> str:
    """The card as the reader sees it; the writer's working fields are left out."""
    c = ce.parse_card(raw)
    h, d, t = c.get("hook", {}), c.get("doors", {}), c.get("tags", {})
    return "\n".join([
        f"[tags] {t.get('field', '')} · {t.get('year', '')} · {t.get('evidence', '')}",
        f"[hook] {h.get('headline', '')}\n{h.get('line', '')}",
        f"[the idea] {c.get('idea', '')}",
        f"[how it works] {c.get('how', '')}",
        f"[what it shows, and its limits] {c.get('result', '')}",
        "[where it leads] Connects to: " + " · ".join(d.get("connects_to") or []) +
        "\nOpen questions: " + " / ".join(d.get("open_questions") or []) +
        f"\nSource: {d.get('source', '')}",
    ])


# ---------------------------------------------------------------------------
# Judge calls
# ---------------------------------------------------------------------------
def ask(client, task: str, body: str, schema: dict) -> tuple[dict, dict]:
    msg = client.messages.create(
        model=MODEL, max_tokens=MAX_TOKENS,
        system=SYSTEM.format(profile=ce.load_reader_profile()),
        messages=[{"role": "user", "content": f"{body}\n\n{task}"}],
        # this SDK version has no output_config argument yet, so send it as a raw body field
        extra_body={"output_config": {"effort": EFFORT, "format": {"type": "json_schema", "schema": schema}}})
    if msg.stop_reason != "end_turn":
        raise RuntimeError(f"judge stopped on {msg.stop_reason}")
    text = "".join(b.text for b in msg.content if b.type == "text")
    return json.loads(text), {"in": msg.usage.input_tokens, "out": msg.usage.output_tokens}


def judge_single(client, key: str) -> dict:
    pid = key.split("/")[-1]
    body = f"{paper_context(pid)}\n\nCARD\n{card_for_judge(raw_card(key))}"
    verdicts, usage = ask(client, SINGLE_TASK, body, SINGLE_SCHEMA)
    return {"verdicts": verdicts, "usage": usage}


def judge_pair(client, key_x: str, key_y: str) -> dict:
    """Both orders. A verdict counts only if the two orders agree."""
    pid = key_x.split("/")[-1]
    cards = {k: card_for_judge(raw_card(k)) for k in (key_x, key_y)}
    runs, usage = [], {"in": 0, "out": 0}
    for first, second in ((key_x, key_y), (key_y, key_x)):
        body = f"{paper_context(pid)}\n\nCARD 1\n{cards[first]}\n\nCARD 2\n{cards[second]}"
        v, u = ask(client, PAIR_TASK, body, PAIR_SCHEMA)
        # translate "1" / "2" back to the card keys
        runs.append({k: {**x, "winner": {"1": first, "2": second}.get(x["verdict"], "tie")} for k, x in v.items()})
        usage = {n: usage[n] + u[n] for n in usage}
    result = {k: runs[0][k]["winner"] if runs[0][k]["winner"] == runs[1][k]["winner"] else "inconsistent"
              for k in PAIR_KEYS}
    return {"result": result, "orders": runs, "usage": usage}


def _store(name: str) -> tuple[Path, dict]:
    path = JUDGE_DIR / f"{name}.json"
    return path, json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def _cost(usage: dict) -> float:
    return (usage["in"] * PRICE_IN + usage["out"] * PRICE_OUT) / 1e6


# ---------------------------------------------------------------------------
# Labels and agreement
# ---------------------------------------------------------------------------
def load_labels() -> dict:
    return json.loads(LABELS.read_text(encoding="utf-8")) if LABELS.exists() else {}


def agreement(labels: dict, judged: dict, standard: str) -> dict:
    rows = []
    for key, lab in sorted(labels.items()):
        j = judged.get(f"{JUDGE_VERSION}:{key}")
        if lab.get("seen") or not j or lab.get("standard", STANDARD) != standard:
            continue
        rows.append((key, lab["label"], j["verdicts"]["understood"]["verdict"],
                     j["verdicts"]["understood"]["reason"], lab.get("note", "")))
    strict = [r for r in rows if (r[1] == "yes") == (r[2] == "yes")]       # partly counts as no
    clear = [r for r in rows if r[1] != "partly"]
    clear_ok = [r for r in clear if r[1] == r[2]]
    return {"rows": rows, "n": len(rows), "agree": len(strict),
            "n_clear": len(clear), "agree_clear": len(clear_ok)}


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("single", help="judge cards one at a time")
    s.add_argument("targets", nargs="+", help="card keys or cards files / runs")
    s.add_argument("--again", action="store_true", help="re-judge cards already judged")
    p = sub.add_parser("pair", help="compare two versions of the same cards, both orders")
    p.add_argument("x", help="cards file or run, e.g. context_test/A")
    p.add_argument("y", help="cards file or run, e.g. context_test/B")
    l = sub.add_parser("label", help="store an owner label")
    l.add_argument("key")
    l.add_argument("label", choices=["yes", "partly", "no"])
    l.add_argument("--note", default="")
    l.add_argument("--seen", action="store_true", help="the judge has seen this label (prompt example)")
    l.add_argument("--standard", default=STANDARD, choices=STANDARDS, help="which label question was asked")
    sub.add_parser("agree", help="judge vs owner agreement on unseen labels")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    JUDGE_DIR.mkdir(parents=True, exist_ok=True)

    if args.cmd == "label":
        raw_card(args.key)   # fails early on a key that names no card
        labels = load_labels()
        labels[args.key] = {"label": args.label, "note": args.note, "seen": args.seen,
                            "standard": args.standard, "date": date.today().isoformat()}
        LABELS.parent.mkdir(exist_ok=True)
        LABELS.write_text(json.dumps(labels, indent=2), encoding="utf-8")
        print(f"{args.key}: {args.label} [{args.standard}] ({len(labels)} labels)")
        return

    if args.cmd == "agree":
        _, judged = _store("single")
        labels = load_labels()
        found = False
        for standard in STANDARDS:
            a = agreement(labels, judged, standard)
            if not a["n"]:
                continue
            found = True
            print(f"Judge {JUDGE_VERSION} vs owner, criterion 'understood', standard {standard}: "
                  f"{a['n']} unseen labels")
            print(f"  agreement (partly = no):   {a['agree']}/{a['n']} = {a['agree'] / a['n']:.0%}")
            if a["n_clear"]:
                print(f"  excluding 'partly':        {a['agree_clear']}/{a['n_clear']} = "
                      f"{a['agree_clear'] / a['n_clear']:.0%}")
            if standard == STANDARD:
                trusted = a["n"] >= TRUST_MIN_LABELS and a["agree"] / a["n"] >= TRUST_AGREEMENT
                print(f"  trusted: {'yes' if trusted else 'no'} (needs >= {TRUST_AGREEMENT:.0%} "
                      f"on >= {TRUST_MIN_LABELS} labels)\n")
            else:
                print("  (older standard: reported only, never counts towards trust)\n")
            for key, owner, judge, reason, note in a["rows"]:
                mark = "  " if (owner == "yes") == (judge == "yes") else "≠ "
                print(f"{mark}{key}: owner {owner}, judge {judge}. Judge: {reason}" + (f" | Owner: {note}" if note else ""))
            print()
        if not found:
            sys.exit(f"no unseen labels with a judgement from judge version {JUDGE_VERSION}; run single first")
        return

    client = ce.anthropic.Anthropic()
    if args.cmd == "single":
        path, store = _store("single")
        keys = [k for t in args.targets for k in expand(t)]
        cost = 0.0
        for key in keys:
            if f"{JUDGE_VERSION}:{key}" in store and not args.again:
                continue
            r = judge_single(client, key)
            store[f"{JUDGE_VERSION}:{key}"] = r
            path.write_text(json.dumps(store, indent=2), encoding="utf-8")   # saved per card
            cost += _cost(r["usage"])
            v = r["verdicts"]
            print(f"  {key}: " + " ".join(f"{k}={v[k]['verdict']}" for k in CRITERIA), flush=True)
        print(f"\nJudge {JUDGE_VERSION}, {len(keys)} cards, ${cost:.2f} this run. Reasons in {path}")

    if args.cmd == "pair":
        path, store = _store("pairs")
        xs = {k.split("/")[-1]: k for k in expand(args.x)}
        ys = {k.split("/")[-1]: k for k in expand(args.y)}
        tally, cost = {k: {} for k in PAIR_KEYS}, 0.0
        for pid in sorted(set(xs) & set(ys)):
            r = judge_pair(client, xs[pid], ys[pid])
            store[f"{JUDGE_VERSION}:{xs[pid]}|{ys[pid]}"] = r
            path.write_text(json.dumps(store, indent=2), encoding="utf-8")
            cost += _cost(r["usage"])
            named = {k: {xs[pid]: args.x, ys[pid]: args.y}.get(w, w) for k, w in r["result"].items()}
            for k, w in named.items():
                tally[k][w] = tally[k].get(w, 0) + 1
            print(f"  {pid}: " + " ".join(f"{k}={w}" for k, w in named.items()), flush=True)
        print(f"\nJudge {JUDGE_VERSION}, both orders; a verdict counts only if both orders agree.")
        for k, t in tally.items():
            print(f"  {k:14} " + ", ".join(f"{w} {n}" for w, n in sorted(t.items())))
        print(f"${cost:.2f} this run. Reasons in {path}")


if __name__ == "__main__":
    main()
