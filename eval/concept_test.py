#!/usr/bin/env python3
"""
T1 concept background test (#18): does concept background make far-field cards understood?

For each paper:
    1. Concept step (Haiku): from the abstract, introduction and reader profile, name the 2-3
       concepts outside the profile that the card needs.
    2. Background fetch: the lead section of each concept's Wikipedia article, falling back to a
       parent concept. Haiku confirms the article matches the concept. Articles are cached.
    3. Card (Sonnet, effort medium, key sections incl. results) with eval/variants/v5_concepts.txt:
       v5 plus the background block, the instruction to explain each concept from it, and a truth
       rule that splits paper claims (trace to the paper) from explanations (trace to the background).
    4. Check (Haiku): every explanation sentence the card lists is checked against the background
       text of its concept; sentences that go beyond it are flagged.

Run (same setup as cards_eval.py; normal API)
    python concept_test.py                 # the T1 papers; cards already made are skipped
    python concept_test.py --only d07,d09
    python concept_test.py --render        # rebuild the page and report; no API calls

Output (eval/out/, gitignored)
    t1_cards.html          single cards for the owner to rate (got what was found and why: yes/partly/no)
    t1_cards.json          raw cards with concepts, sources, checks, tokens; card keys t1_cards/<id> for judge.py
    t1_report.md           per card: concepts, background titles, flags, tokens and cost
    concepts/<title>.json  cached Wikipedia lead sections
"""

import argparse
import json
import re
import sys
import time
from pathlib import Path

import requests
import yaml

import cards_eval as ce

CARD_MODEL, CARD_EFFORT = ce.MODEL, "medium"
HELPER = "claude-haiku-5-5"
PRICES = {ce.MODEL: (2.0, 10.0), HELPER: (0.10, 0.50)}   # $ per M tokens (input, output), list price
PROMPT = ce.HERE / "variants" / "v5_concepts.txt"
RESULTS = ce.OUT / "t1_cards.json"
CONCEPT_CACHE = ce.OUT / "concepts"
LEAD_MAX = 2_500     # chars of each Wikipedia lead section
WIKI = "https://en.wikipedia.org/w/api.php"
# Wikipedia's API policy asks for a descriptive User-Agent with a contact; generic ones get throttled
WIKI_UA = {"User-Agent": "frontier-feed-eval/0.1 (https://github.com/pradyten/frontier-feed)"}


def wiki_get(params: dict) -> dict:
    for attempt in range(5):
        r = requests.get(WIKI, headers=WIKI_UA, timeout=30, params={**params, "format": "json"})
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(int(r.headers.get("Retry-After", 0) or 0) or 5 * 2 ** attempt)
    r.raise_for_status()

# Far-field frontier papers from the approved dev set (eval/paper_sets.yaml), plus one classic.
T1_IDS = ["d07", "d09", "d11", "d12", "d13", "d15", "d17", "d19"]

EXPLANATIONS_FORMAT = ('\n"explanations" lists, word for word, every sentence of the card that explains a '
                       'concept from the BACKGROUND, with the concept it explains; [] if none.')


# ---------------------------------------------------------------------------
# Helper model calls (Haiku, structured output)
# ---------------------------------------------------------------------------
def helper(client, system: str, message: str, schema: dict, usage: dict) -> dict:
    msg = client.messages.create(
        model=HELPER, max_tokens=8000, system=system,
        messages=[{"role": "user", "content": message}],
        # this SDK version has no output_config argument yet, so send it as a raw body field
        extra_body={"output_config": {"effort": "medium", "format": {"type": "json_schema", "schema": schema}}})
    if msg.stop_reason != "end_turn":
        raise RuntimeError(f"helper stopped on {msg.stop_reason}")
    add_usage(usage, HELPER, msg.usage)
    return json.loads("".join(b.text for b in msg.content if b.type == "text"))


def add_usage(usage: dict, model: str, u) -> None:
    m = usage.setdefault(model, {"in": 0, "out": 0})
    m["in"] += u.input_tokens
    m["out"] += u.output_tokens


def cost(usage: dict) -> float:
    return sum((u["in"] * PRICES[m][0] + u["out"] * PRICES[m][1]) / 1e6 for m, u in usage.items())


def obj(props: dict) -> dict:
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


STR = {"type": "string"}
CONCEPTS_SCHEMA = obj({"concepts": {"type": "array", "items": obj(
    {"name": STR, "why_needed": STR, "wikipedia_title": STR, "parent": STR, "parent_wikipedia_title": STR})}})
MATCH_SCHEMA = obj({"reason": STR, "match": {"type": "boolean"}})
CHECK_SCHEMA = obj({"reason": STR, "supported": {"type": "boolean"}})

CONCEPTS_SYSTEM = """You prepare background for a card that explains one paper to one reader.

THE READER
{profile}

Read the paper's abstract and introduction. Name the 2 or 3 concepts outside the reader's \
profile that a card explaining what the paper found and why it matters cannot do without. \
Prefer the most basic concept that unlocks the paper (the Hall effect, not "in-plane anomalous \
Hall response"); skip concepts the reader already has. For each, give the title of the English \
Wikipedia article most likely to explain it, a broader parent concept, and the parent's article title."""

MATCH_SYSTEM = """Decide whether an encyclopedia article explains a concept in the sense a paper \
uses it. Answer match = true only if the article's opening is about that concept (or the concept \
is its clear main subject), not a namesake, a different field's meaning, or a list page."""

CHECK_SYSTEM = """You check one sentence of a science card against the background text it was \
meant to come from. supported = true only if everything the sentence says about the concept is \
stated in, or follows directly from, the background text. Statements about the paper itself are \
not your concern; judge only the explanation of the concept."""


# ---------------------------------------------------------------------------
# Background
# ---------------------------------------------------------------------------
def wiki_lead(title: str) -> dict | None:
    """Lead section of an English Wikipedia article (redirects followed, search as a fallback)."""
    CONCEPT_CACHE.mkdir(parents=True, exist_ok=True)
    cache = CONCEPT_CACHE / (re.sub(r"[^\w\-]+", "_", title.lower()).strip("_") + ".json")
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8")) or None

    def extract(t):
        page = next(iter(wiki_get({
            "action": "query", "prop": "extracts|pageprops", "ppprop": "disambiguation", "exintro": 1,
            "explaintext": 1, "redirects": 1, "titles": t})["query"]["pages"].values()))
        text = (page.get("extract") or "").strip()
        if not text or "missing" in page or "disambiguation" in page.get("pageprops", {}):
            return None
        return page["title"], text

    found = extract(title)
    if not found:   # no article by that title: take the top search hit
        hits = wiki_get({"action": "query", "list": "search", "srsearch": title, "srlimit": 1})["query"]["search"]
        found = extract(hits[0]["title"]) if hits else None
    lead = None
    if found:
        lead = {"title": found[0], "text": found[1][:LEAD_MAX],
                "url": "https://en.wikipedia.org/wiki/" + found[0].replace(" ", "_")}
    cache.write_text(json.dumps(lead), encoding="utf-8")
    time.sleep(0.5)
    return lead


def background_for(client, paper_title: str, concepts: list, usage: dict) -> list:
    out = []
    for c in concepts[:3]:
        chosen = None
        for name, title, level in ((c["name"], c["wikipedia_title"], "concept"),
                                   (c["parent"], c["parent_wikipedia_title"], "parent")):
            lead = wiki_lead(title)
            if not lead:
                continue
            m = helper(client, MATCH_SYSTEM,
                       f"Concept: {name}\nWhy the card needs it: {c['why_needed']}\nPaper: {paper_title}\n\n"
                       f"Article: {lead['title']}\n{lead['text'][:1500]}", MATCH_SCHEMA, usage)
            if m["match"]:
                chosen = {**lead, "level": level, "match_reason": m["reason"]}
                break
        out.append({"concept": c["name"], "why_needed": c["why_needed"], "source": chosen})
    return out


def background_block(bg: list) -> str:
    blocks = [f"[Concept: {b['concept']} | Wikipedia: {b['source']['title']}]\n{b['source']['text']}"
              for b in bg if b["source"]]
    return "BACKGROUND (encyclopedia lead sections; explain concepts from these)\n\n" + "\n\n".join(blocks)


# ---------------------------------------------------------------------------
# One paper
# ---------------------------------------------------------------------------
def intro_text(data: dict) -> str:
    sections, _ = ce.key_sections(data["text"])
    return sections.split("\n\n[", 1)[0][:7000]   # the first block: introduction (or the head)


def run_paper(client, system: str, p: dict, data: dict) -> dict:
    usage, meta = {}, data["meta"]
    concepts = helper(client, CONCEPTS_SYSTEM.format(profile=ce.load_reader_profile()),
                      f"Title: {meta['title']}\n\nABSTRACT\n{meta['abstract']}\n\nINTRODUCTION\n{intro_text(data)}",
                      CONCEPTS_SCHEMA, usage)["concepts"]
    bg = background_for(client, meta["title"], concepts, usage)

    t0 = time.monotonic()
    msg = client.messages.create(
        model=CARD_MODEL, max_tokens=ce.MAX_TOKENS, system=system,
        messages=[{"role": "user", "content": ce.user_message(p, data) + "\n\n" + background_block(bg)}],
        extra_body={"output_config": {"effort": CARD_EFFORT}})
    seconds = round(time.monotonic() - t0, 1)
    add_usage(usage, CARD_MODEL, msg.usage)
    raw = "".join(b.text for b in msg.content if b.type == "text")

    checks = []
    try:
        explanations = ce.parse_card(raw).get("explanations") or []
    except Exception:
        explanations = []
    texts = {b["concept"].lower(): b["source"] for b in bg if b["source"]}

    def source_for(concept: str):
        # the card may name a concept a little differently ("Hall effect" vs "the Hall effect")
        c = concept.lower().strip()
        return texts.get(c) or next((s for k, s in texts.items() if k in c or c in k), None)

    for e in explanations:
        src = source_for(str(e.get("concept", "")))
        if not src:
            checks.append({**e, "supported": False, "reason": "no background text for this concept"})
            continue
        r = helper(client, CHECK_SYSTEM, f"Concept: {e['concept']}\n\nBACKGROUND ({src['title']})\n"
                   f"{src['text']}\n\nSENTENCE\n{e['sentence']}", CHECK_SCHEMA, usage)
        checks.append({**e, **r})

    return {"raw": raw, "stop": msg.stop_reason, "seconds": seconds, "concepts": concepts,
            "background": bg, "checks": checks, "usage": usage, "cost": round(cost(usage), 4)}


# ---------------------------------------------------------------------------
# Page and report
# ---------------------------------------------------------------------------
def write_page(papers, loaded, results) -> Path:
    cards = "\n".join(ce.card_html(p, loaded[p["id"]]["meta"], results[p["id"]]["raw"], show_limits=False)
                      for p in papers if p["id"] in results)
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>T1 concept cards</title>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:wght@700&family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>{ce.CSS}</style></head><body><main>
<h1>T1 cards</h1>
<p class="note">For each card: did you get what was found and why it matters? Yes, partly or no, with an optional note.</p>
{cards}
</main></body></html>"""
    path = ce.OUT / "t1_cards.html"
    path.write_text(page, encoding="utf-8")
    return path


def write_report(papers, results) -> Path:
    lines, total = [], 0.0
    for p in papers:
        r = results.get(p["id"])
        if not r:
            continue
        total += r["cost"]
        try:
            issues = "; ".join(ce.limit_issues(ce.parse_card(r["raw"]))) or "ok"
        except Exception as e:
            issues = f"could not parse: {e}"
        tok = ", ".join(f"{m.split('-')[1]} {u['in']} in / {u['out']} out" for m, u in r["usage"].items())
        lines += [f"### {p['id']} · {p['field']}",
                  f"- stop {r['stop']}, {r['seconds']} s card call; tokens: {tok}; ${r['cost']:.3f}",
                  f"- limit check: {issues}", "- concepts and background:"]
        for b in r["background"]:
            s = b["source"]
            src = (f"[{s['title']}]({s['url']})" + (" (parent concept)" if s["level"] == "parent" else "")
                   if s else "**no matching article**")
            lines.append(f"  - {b['concept']}: {src}")
        flagged = [c for c in r["checks"] if not c["supported"]]
        lines.append(f"- explanation sentences: {len(r['checks'])} listed, {len(flagged)} flagged")
        lines += [f"  - ⚠ {c['concept']}: \"{c['sentence']}\" ({c['reason']})" for c in flagged]
        lines.append("")
    lines.append(f"**Total: ${total:.2f} at list price.**")
    path = ce.OUT / "t1_report.md"
    path.write_text("\n".join(lines), encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="run only these paper ids, comma-separated")
    ap.add_argument("--render", action="store_true", help="rebuild page and report; no API calls")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    dev = {p["id"]: p for p in yaml.safe_load(ce.SETS_FILE.read_text(encoding="utf-8"))["dev"]}
    papers = [dev[i] for i in T1_IDS]
    only = {x.strip() for x in args.only.split(",")} if args.only else None
    if (only or set()) - set(T1_IDS):
        sys.exit("unknown paper id")
    results = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}

    print("Fetching papers ...")
    loaded = {}
    for p in papers:
        loaded[p["id"]] = ce.load_paper(p)
        print(f"  {p['id']} {loaded[p['id']]['meta']['title'][:70]}")

    if not args.render:
        ce.PROMPT_FILE = PROMPT
        system = ce.system_prompt().replace('  "doors":', '  "explanations": [{"concept": "...", "sentence": "..."}],\n  "doors":') \
            + EXPLANATIONS_FORMAT
        client = ce.anthropic.Anthropic()
        for p in papers:
            if (only and p["id"] not in only) or p["id"] in results:
                continue
            print(f"  {p['id']} ...", flush=True)
            r = run_paper(client, system, p, loaded[p["id"]])
            results[p["id"]] = r
            ce.OUT.mkdir(exist_ok=True)
            RESULTS.write_text(json.dumps(results, indent=2), encoding="utf-8")   # saved per card
            flagged = sum(not c["supported"] for c in r["checks"])
            print(f"    stop={r['stop']} {r['seconds']}s ${r['cost']:.3f} concepts: "
                  + ", ".join(f"{b['concept']} -> {b['source']['title'] if b['source'] else 'NONE'}"
                              for b in r["background"])
                  + f" | explanations {len(r['checks'])}, flagged {flagged}", flush=True)

    print(f"\nWrote {write_page(papers, loaded, results)}")
    print(f"Wrote {write_report(papers, results)}")


if __name__ == "__main__":
    main()
