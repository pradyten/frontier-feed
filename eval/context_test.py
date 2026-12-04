#!/usr/bin/env python3
"""
Context test (#13): does a background rule or expert commentary make cards teach better?

Three runs, all Sonnet 5.5 at effort medium with the same key-sections input (cards_eval.py):
    A  eval/variants/v5.txt             v5 unchanged                       all 10 papers
    B  eval/variants/v5_background.txt  principle 1 allows background      all 10 papers
    C  same prompt as B                 + expert commentary in the input   the 5 coverage papers
B and C also return a "background" list: every sentence taken from the model's own knowledge.
The variants are experiments, not candidate prompts. v5.txt is a verbatim copy of
prompts/card_v5.txt (PR #11, unmerged); v5_background.txt changes only principle 1.

Run (same setup as cards_eval.py; normal API, one timed call per card)
    python context_test.py                 # all runs; cards already saved are skipped
    python context_test.py --runs A,B --only c01,n03
    python context_test.py --render        # rebuild the pages and the report from saved cards

Commentary: eval/commentary/<id>.txt (gitignored), the article text only. The script tries to
fetch it from the article URL; if a site blocks that, save the text there by hand.
Papers a site won't serve: save the PDF as eval/papers/<id>.pdf (gitignored).

Output (eval/out/, gitignored)
    blind_pairs.html        A vs B on all 10 papers, then B vs C on the 5 coverage papers, each
                            pair labelled only "1" and "2" in random order
    blind_key.json          which label is which run. Open it only after all choices are made.
    context_test.json       raw cards with tokens, stop reason and seconds per call
    context_test_report.md  per-card numbers, limit checks, background lists, total cost
"""

import argparse
import html
import json
import random
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

import requests

import cards_eval as ce

EFFORT = "medium"
VARIANTS = ce.HERE / "variants"
COMMENTARY = ce.HERE / "commentary"
RESULTS = ce.OUT / "context_test.json"
PRICE_IN, PRICE_OUT = 2.0, 10.0   # $ per million tokens, list price (see cards_eval.py)

RUNS = {
    "A": {"prompt": VARIANTS / "v5.txt", "background": False, "commentary": False},
    "B": {"prompt": VARIANTS / "v5_background.txt", "background": True, "commentary": False},
    "C": {"prompt": VARIANTS / "v5_background.txt", "background": True, "commentary": True},
}

# Fresh papers: none in the M0 set or the pilot. c = has expert coverage, n = has none.
PAPERS = [
    {"id": "c01", "field": "Pure maths", "source": "arxiv:2110.06335",
     "commentary": {"outlet": "Quanta Magazine", "date": "2026-01-20",
                    "url": "https://www.quantamagazine.org/two-twisty-shapes-resolve-a-centuries-old-topology-puzzle-20260120/"}},
    {"id": "c02", "field": "Physics (quantum chemistry)", "source": "arxiv:2601.04621",
     "commentary": {"outlet": "Quanta Magazine", "date": "2026-05-29",
                    "url": "https://www.quantamagazine.org/key-chemistry-question-answered-no-quantum-computer-required-20260529/"}},
    {"id": "c03", "field": "Chips", "source": "arxiv:2312.04836",
     "commentary": {"outlet": "IEEE Spectrum", "date": "2025-05-19",
                    "url": "https://spectrum.ieee.org/thermodynamic-computing-normal-computing"}},
    {"id": "c04", "field": "Astrophysics", "source": "arxiv:2607.15352",
     "commentary": {"outlet": "Quanta Magazine", "date": "2026-10-30",
                    "url": "https://www.quantamagazine.org/a-new-map-of-empty-space-challenges-a-tranquil-picture-of-the-galaxy-20261030/"}},
    # the article also covers a Google result (2603.28846); C cards are checked for mixing it in
    {"id": "c05", "field": "Quantum computing", "source": "arxiv:2603.28627",
     "commentary": {"outlet": "Quanta Magazine", "date": "2026-04-03",
                    "url": "https://www.quantamagazine.org/new-advances-bring-the-era-of-quantum-computers-closer-than-ever-20260403/"}},
    {"id": "n01", "field": "Condensed matter", "source": "arxiv:2502.10018"},
    {"id": "n02", "field": "Pure maths", "source": "arxiv:2505.16910"},
    {"id": "n03", "field": "Astrophysics", "source": "arxiv:2511.19620"},
    {"id": "n04", "field": "Particle physics", "source": "arxiv:2503.22382"},
    {"id": "n05", "field": "CS (control)", "source": "arxiv:2502.11089"},
]

BACKGROUND_FORMAT = ('\n"background" lists, word for word, every sentence of the card that comes from '
                     'your own knowledge rather than the supplied text (principle 1); [] if none.')
COMMENTARY_NOTE = ("Use the commentary for framing and why the work matters. Attribute any\n"
                   "opinion to the commentary. Claims about the paper still trace to the paper.")


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def system_for(run: dict) -> str:
    ce.PROMPT_FILE = run["prompt"]
    system = ce.system_prompt()
    if run["background"]:
        system = system.replace('  "doors":', '  "background": ["..."],\n  "doors":') + BACKGROUND_FORMAT
    return system


class _Paragraphs(HTMLParser):
    """Text of the <p> elements of an article page, grouped by their enclosing container.

    The article body is the container with the most text; newsletter boxes, footers and
    reader comments sit in other containers and are dropped.
    """
    BOXES = {"div", "article", "section", "main", "aside", "footer", "header"}

    def __init__(self):
        super().__init__()
        self.stack, self.depth, self.buf, self.groups = [], 0, [], {}

    def handle_starttag(self, tag, attrs):
        if tag in self.BOXES:
            self.stack.append(f"{tag}.{dict(attrs).get('class', '')}")
        elif tag == "p":
            self.depth += 1

    def handle_endtag(self, tag):
        if tag in self.BOXES and self.stack:
            self.stack.pop()
        elif tag == "p" and self.depth:
            self.depth -= 1
            text = re.sub(r"\s+", " ", "".join(self.buf)).strip()
            if len(text.split()) >= 8:   # drop captions, bylines and button text
                # keyed by the innermost container, so a body split around figures stays whole
                self.groups.setdefault(self.stack[-1] if self.stack else "", []).append(text)
            self.buf = []

    def handle_data(self, data):
        if self.depth:
            self.buf.append(data)

    @property
    def paras(self) -> list[str]:
        return max(self.groups.values(), key=lambda ps: sum(len(p.split()) for p in ps), default=[])


def load_commentary(p: dict) -> str | None:
    c = p.get("commentary")
    if not c:
        return None
    path = COMMENTARY / f"{p['id']}.txt"
    if not path.exists():
        try:
            r = requests.get(c["url"], headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
            r.raise_for_status()
            parser = _Paragraphs()
            parser.feed(r.text)
            text = "\n\n".join(parser.paras)
            if len(text.split()) < 300:
                raise RuntimeError(f"only {len(text.split())} words of article text found")
            COMMENTARY.mkdir(exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except Exception as e:
            print(f"  {p['id']} commentary missing ({e}). Save the article text as {path}")
            return None
    return path.read_text(encoding="utf-8").strip()


def user_message(p: dict, data: dict, commentary: str | None) -> str:
    msg = ce.user_message(p, data)
    if commentary:
        c = p["commentary"]
        msg += f"\n\nEXPERT COMMENTARY ({c['outlet']}, {c['date']}): {commentary}\n{COMMENTARY_NOTE}"
    return msg


# ---------------------------------------------------------------------------
# Calls
# ---------------------------------------------------------------------------
def call(client, system: str, message: str) -> dict:
    t0 = time.monotonic()
    msg = client.messages.create(model=ce.MODEL, max_tokens=ce.MAX_TOKENS, system=system,
                                 messages=[{"role": "user", "content": message}],
                                 extra_body={"output_config": {"effort": EFFORT}})
    seconds = round(time.monotonic() - t0, 1)
    u = msg.usage
    d = getattr(u, "output_tokens_details", None)
    thinking = d.get("thinking_tokens") if isinstance(d, dict) else getattr(d, "thinking_tokens", None)
    return {"raw": "".join(b.text for b in msg.content if b.type == "text"),
            "stop": msg.stop_reason, "in": u.input_tokens, "out": u.output_tokens,
            "thinking": thinking, "seconds": seconds}


# ---------------------------------------------------------------------------
# Blind pairs and report
# ---------------------------------------------------------------------------
PAIR_CSS = """
.pair{margin:0 0 40px}
.pair h2{font:700 18px/1.3 'Bricolage Grotesque',system-ui,sans-serif;margin:0 0 10px}
.cols{display:grid;grid-template-columns:1fr;gap:12px}
@media(min-width:900px){main{max-width:1240px}.cols{grid-template-columns:1fr 1fr}}
.tag{font:700 20px 'IBM Plex Mono',monospace;color:#5536E6;margin:0 0 6px}
"""


def write_blind(papers, loaded, results) -> None:
    rng = random.SystemRandom()
    rounds = [("Round 1", "A", "B", papers),
              ("Round 2", "B", "C", [p for p in papers if p.get("commentary")])]
    body, key = [], {}
    for title, x, y, ps in rounds:
        body.append(f"<h1>{title}</h1>")
        for i, p in enumerate(ps, 1):
            if p["id"] not in results.get(x, {}) or p["id"] not in results.get(y, {}):
                continue
            order = [x, y] if rng.random() < 0.5 else [y, x]
            pair_id = f"{title[-1]}.{i}"
            key[pair_id] = {"paper": p["id"], "1": order[0], "2": order[1]}
            meta = loaded[p["id"]]["meta"]
            cols = "".join(f'<div><p class="tag">{n}</p>'
                           f'{ce.card_html(p, meta, results[r][p["id"]]["raw"], show_limits=False)}</div>'
                           for n, r in zip("12", order))
            body.append(f'<section class="pair"><h2>Pair {pair_id} · {html.escape(p["field"])} · '
                        f'{html.escape(meta["title"] or p["id"])}</h2><div class="cols">{cols}</div></section>')
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Blind card pairs</title>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:wght@700&family=IBM+Plex+Mono:wght@400;500;700&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>{ce.CSS}{PAIR_CSS}</style></head><body><main>
<p class="note">For each pair, pick the card that teaches you more (or call it even) and note why.
Cards are labelled 1 and 2 in random order.</p>
{"".join(body)}
</main></body></html>"""
    (ce.OUT / "blind_pairs.html").write_text(page, encoding="utf-8")
    (ce.OUT / "blind_key.json").write_text(json.dumps(key, indent=2))


def write_report(papers, results) -> Path:
    lines, cost, n = ["## Per card", "",
                      "| Paper | Run | In | Out | Thinking | Stop | Seconds | Limit check |",
                      "|---|---|---|---|---|---|---|---|"], 0.0, 0
    for p in papers:
        for r in "ABC":
            c = results.get(r, {}).get(p["id"])
            if not c:
                continue
            try:
                issues = "; ".join(ce.limit_issues(ce.parse_card(c["raw"]))) or "ok"
            except Exception as e:
                issues = f"could not parse: {e}"
            lines.append(f"| {p['id']} | {r} | {c['in']} | {c['out']} | {c['thinking']} | {c['stop']} "
                         f"| {c['seconds']} | {issues} |")
            cost += (c["in"] * PRICE_IN + c["out"] * PRICE_OUT) / 1e6
            n += 1
    lines += ["", f"{n} cards, ${cost:.2f} at list price.", "", "## Background lists (B and C)", ""]
    for p in papers:
        for r in "BC":
            c = results.get(r, {}).get(p["id"])
            if not c:
                continue
            try:
                bg = ce.parse_card(c["raw"]).get("background") or []
            except Exception:
                bg = ["(card did not parse)"]
            lines.append(f"**{p['id']} {r}** ({p['field']})")
            lines += [f"- {s}" for s in bg] or ["- (none)"]
            lines.append("")
    path = ce.OUT / "context_test_report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", default="A,B,C", help="comma-separated runs, e.g. A,B")
    ap.add_argument("--only", help="run only these paper ids, comma-separated")
    ap.add_argument("--render", action="store_true", help="rebuild pages and report; no API calls")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    runs = [r.strip() for r in args.runs.split(",")]
    only = {x.strip() for x in args.only.split(",")} if args.only else None
    if set(runs) - set(RUNS) or (only or set()) - {p["id"] for p in PAPERS}:
        sys.exit("unknown run or paper id")
    papers = [p for p in PAPERS if not only or p["id"] in only]
    results = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}

    print("Fetching papers and commentary ...")
    loaded, commentary = {}, {}
    for p in PAPERS:
        try:
            loaded[p["id"]] = ce.load_paper(p)
            _, how = ce.key_sections(loaded[p["id"]]["text"])
            print(f"  {p['id']} ok  {(loaded[p['id']]['meta']['title'] or '(title from text)')[:60]}\n"
                  f"        sections: {how} chars")
        except Exception as e:
            print(f"  {p['id']} SKIPPED: {e}")
        commentary[p["id"]] = load_commentary(p)

    if not args.render:
        client = ce.anthropic.Anthropic()
        for r in runs:
            run = RUNS[r]
            system = system_for(run)
            for p in papers:
                if p["id"] not in loaded or p["id"] in results.get(r, {}):
                    continue
                if run["commentary"] and not commentary[p["id"]]:
                    continue   # C runs only where commentary exists
                msg = user_message(p, loaded[p["id"]], commentary[p["id"]] if run["commentary"] else None)
                print(f"  {r} {p['id']} ...", flush=True)
                c = call(client, system, msg)
                print(f"    stop={c['stop']} in={c['in']} out={c['out']} thinking={c['thinking']} "
                      f"{c['seconds']}s", flush=True)
                results.setdefault(r, {})[p["id"]] = c
                ce.OUT.mkdir(exist_ok=True)
                RESULTS.write_text(json.dumps(results, indent=2))   # saved per card, so a re-run resumes

    write_blind(PAPERS, loaded, results)
    print(f"\nWrote {ce.OUT / 'blind_pairs.html'} (key in blind_key.json; don't open it yet)")
    print(f"Wrote {write_report(PAPERS, results)}")


if __name__ == "__main__":
    main()
