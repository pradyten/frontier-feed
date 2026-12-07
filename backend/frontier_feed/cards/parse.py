"""Labelled-line card output (T2, #19) -> fields -> sentences, each with its citations.

Citations and structured outputs can't be combined, so the card comes back as labelled lines.
"""

from __future__ import annotations

import re

FIELDS = ["HEADLINE", "LINE", "IDEA", "HOW", "RESULT", "CONNECTS", "QUESTIONS", "SOURCE", "EXPLAINS"]
REQUIRED = ["HEADLINE", "LINE", "IDEA", "HOW", "RESULT", "CONNECTS", "QUESTIONS", "SOURCE"]
CHECKED = ["HEADLINE", "LINE", "IDEA", "HOW", "RESULT"]   # claims; the doors slide is not checked
# Slides for the uncited-sentence rule: the hook is one slide (headline + line).
SLIDE = {"HEADLINE": "hook", "LINE": "hook", "IDEA": "idea", "HOW": "how", "RESULT": "result"}

LABEL_RE = re.compile(r"^[ \t*#]*(" + "|".join(FIELDS) + r")[ \t*]*:[ \t*]*", re.M)
SENT_RE = re.compile(r"(?<=[.!?])[\"”')\]]?\s+(?=[A-Z0-9\"“(])")
# A split after one of these is not a sentence end ("Fig. 2", "vs. GPT-4", "U.S. Navy", "et al. 2024").
ABBREV_RE = re.compile(r"(?:\b(?:Fig|Figs|Eq|Eqs|Ref|Refs|Sec|Tab|vs|al|approx|cf|e\.g|i\.e|Dr|Prof)\."
                       r"|\b(?:[A-Z]\.){2,})$")


def split_sentences(body: str) -> list[str]:
    out, start = [], 0
    for m in SENT_RE.finditer(body):
        if not ABBREV_RE.search(body[start:m.start()]):
            out.append(body[start:m.start()])
            start = m.end()
    out.append(body[start:])
    return out


def parse(blocks: list) -> dict:
    """blocks: the response content (dicts with type/text/citations)."""
    text, spans = "", []
    for b in blocks:
        if b.get("type") != "text":
            continue
        spans.append((len(text), len(text) + len(b["text"]), b.get("citations") or []))
        text += b["text"]
    labels = list(LABEL_RE.finditer(text))
    found = {}
    for i, m in enumerate(labels):
        end = labels[i + 1].start() if i + 1 < len(labels) else len(text)
        found.setdefault(m.group(1), (m.end(), end))
    out = {"text": text, "missing": [f for f in REQUIRED if f not in found or not
                                     text[found[f][0]:found[f][1]].strip()],
           "fields": {}, "sentences": []}
    for f, (s, e) in found.items():
        body = text[s:e].strip()
        out["fields"][f] = body
        if f not in CHECKED or not body:
            continue
        pos = s + (len(text[s:e]) - len(text[s:e].lstrip()))
        for sent in split_sentences(body):
            a = text.index(sent, pos)
            b = a + len(sent)
            pos = b
            cites = [c for (x, y, cs) in spans if x < b and y > a for c in cs]
            out["sentences"].append({"field": f, "text": sent, "citations": cites})
    out["explains"] = parse_explains(out["fields"].get("EXPLAINS", ""))
    return out


def parse_explains(s: str) -> list[tuple[str, str]]:
    """'concept @ IDEA ; other @ HOW' -> [(concept, "idea"), ...]; unknown slides kept as given."""
    pairs = []
    for part in s.split(";"):
        if "@" not in part:
            continue
        concept, slide = (x.strip() for x in part.rsplit("@", 1))
        if concept and concept.lower() != "none":
            pairs.append((concept, SLIDE.get(slide.upper(), slide.lower())))
    return pairs


def slide_text(parsed: dict, field: str) -> str:
    """A checked field's text from its kept sentences (after the uncited rule); others as written."""
    if field not in CHECKED:
        return parsed["fields"].get(field, "")
    return " ".join(s["text"] for s in parsed["sentences"] if s["field"] == field and not s.get("deleted"))


def as_card(parsed: dict, tags: dict) -> dict:
    """The card in the JSON slide shape the app and the judge read."""
    f = parsed["fields"]
    return {"tags": tags,
            "hook": {"headline": slide_text(parsed, "HEADLINE"), "line": slide_text(parsed, "LINE")},
            "idea": slide_text(parsed, "IDEA"), "how": slide_text(parsed, "HOW"),
            "result": slide_text(parsed, "RESULT"),
            "doors": {"connects_to": [x.strip() for x in f.get("CONNECTS", "").split(";") if x.strip()],
                      "open_questions": [x.strip() for x in f.get("QUESTIONS", "").split("|") if x.strip()],
                      "source": f.get("SOURCE", "")},
            "explains": [{"concept": c, "slide": s} for c, s in parsed.get("explains", [])]}


def shown(card: dict) -> str:
    """The card as the reader sees it, for the gate and the judge."""
    h, d, t = card["hook"], card["doors"], card["tags"]
    return "\n".join([
        f"[tags] {t.get('field', '')} · {t.get('year', '')} · {t.get('evidence', '')}",
        f"[hook] {h['headline']}\n{h['line']}",
        f"[the idea] {card['idea']}",
        f"[how it works] {card['how']}",
        f"[what it shows, and its limits] {card['result']}",
        "[where it leads] Connects to: " + " · ".join(d["connects_to"]) +
        "\nOpen questions: " + " / ".join(d["open_questions"]) + f"\nSource: {d['source']}",
    ])
