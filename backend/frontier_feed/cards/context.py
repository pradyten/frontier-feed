"""Context gathering (requirements §8 step 10): the concepts a card needs and their background.

From T1 (#18, eval/concept_test.py): Haiku names the concepts outside the reader's profile that
the result needs; each gets the lead section of its English Wikipedia article (falling back to a
broader parent concept), and Haiku confirms the article is about that concept. Leads are cached
per concept. Expert commentary is fetched by the ingestion side (signals) and passed in.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path

import requests

from .checks import STR, Ask, _obj

WIKI = "https://en.wikipedia.org/w/api.php"
WIKI_UA = {"User-Agent": "frontier-feed/0.1 (https://github.com/pradyten/frontier-feed)"}
# Characters per lead section. Reason: an encyclopedia lead is the concept's short definition;
# the rest of the article costs tokens the card can't use. Tuning signal: background sentences
# the span check can't support.
LEAD_MAX = 2_500
# Concepts per card: "the concepts the result needs, usually 2-3" (DECISIONS 2026-12-05).
# Reason: one screen per slide can only teach so much. Tuning signal: jargon-gate failures and
# drop-off on concept slides (architecture brief, tunable values).
MAX_CONCEPTS = 3

CONCEPTS_SYSTEM = """You prepare background for a card that explains one paper to one reader.

THE READER
{profile}

Read the paper's abstract and introduction. Name the concepts outside the reader's profile that \
a card explaining what the paper found and why it matters cannot do without: the concepts the \
result needs, usually 2 or 3. Prefer the most basic concept that unlocks the paper (the Hall \
effect, not "in-plane anomalous Hall response"); skip concepts the reader already has. For each, \
give the title of the English Wikipedia article most likely to explain it, a broader parent \
concept, and the parent's article title."""
CONCEPTS_SCHEMA = _obj({"concepts": {"type": "array", "items": _obj(
    {"name": STR, "why_needed": STR, "wikipedia_title": STR, "parent": STR, "parent_wikipedia_title": STR})}})

MATCH_SYSTEM = """Decide whether an encyclopedia article explains a concept in the sense a paper \
uses it. Answer match = true only if the article's opening is about that concept (or the concept \
is its clear main subject), not a namesake, a different field's meaning, or a list page."""
MATCH_SCHEMA = _obj({"reason": STR, "match": {"type": "boolean"}})


def pick_concepts(ask: Ask, profile: str, title: str, abstract: str, intro: str) -> list[dict]:
    r = ask(CONCEPTS_SYSTEM.format(profile=profile),
            f"Title: {title}\n\nABSTRACT\n{abstract}\n\nINTRODUCTION\n{intro[:7000]}", CONCEPTS_SCHEMA)
    return r["concepts"][:MAX_CONCEPTS]


def _wiki_get(params: dict) -> dict:
    for attempt in range(5):
        r = requests.get(WIKI, headers=WIKI_UA, timeout=30, params={**params, "format": "json"})
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        time.sleep(int(r.headers.get("Retry-After", 0) or 0) or 5 * 2 ** attempt)
    r.raise_for_status()
    return {}


def wiki_lead(title: str, cache_dir: Path) -> dict | None:
    """Lead section of an English Wikipedia article (redirects followed, search as a fallback)."""
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache = cache_dir / (re.sub(r"[^\w\-]+", "_", title.lower()).strip("_") + ".json")
    if cache.exists():
        return json.loads(cache.read_text(encoding="utf-8")) or None

    def extract(t):
        page = next(iter(_wiki_get({
            "action": "query", "prop": "extracts|pageprops", "ppprop": "disambiguation", "exintro": 1,
            "explaintext": 1, "redirects": 1, "titles": t})["query"]["pages"].values()))
        text = (page.get("extract") or "").strip()
        if not text or "missing" in page or "disambiguation" in page.get("pageprops", {}):
            return None
        return page["title"], text

    found = extract(title)
    if not found:
        hits = _wiki_get({"action": "query", "list": "search", "srsearch": title, "srlimit": 1})["query"]["search"]
        found = extract(hits[0]["title"]) if hits else None
    lead = None
    if found:
        lead = {"title": found[0], "text": found[1][:LEAD_MAX],
                "url": "https://en.wikipedia.org/wiki/" + found[0].replace(" ", "_")}
    cache.write_text(json.dumps(lead), encoding="utf-8")
    time.sleep(0.5)
    return lead


def background_for(ask: Ask, paper_title: str, concepts: list, cache_dir: Path) -> list[dict]:
    out = []
    for c in concepts:
        chosen = None
        for name, title, level in ((c["name"], c["wikipedia_title"], "concept"),
                                   (c["parent"], c["parent_wikipedia_title"], "parent")):
            lead = wiki_lead(title, cache_dir)
            if not lead:
                continue
            m = ask(MATCH_SYSTEM, f"Concept: {name}\nWhy the card needs it: {c['why_needed']}\n"
                                  f"Paper: {paper_title}\n\nArticle: {lead['title']}\n{lead['text'][:1500]}",
                    MATCH_SCHEMA)
            if m["match"]:
                chosen = {**lead, "level": level}
                break
        out.append({"concept": c["name"], "why_needed": c["why_needed"], "source": chosen})
    return out
