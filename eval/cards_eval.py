#!/usr/bin/env python3
"""
Paper Feed card-quality check: run a card prompt (--prompt, default the locked v4)
through Claude Sonnet 5.5 on a paper set (--set; default the 15-paper M0 set) at production settings
(key sections only, ~8k input tokens; effort medium) and write the cards to one
HTML page you can read on your phone. Cards that break the prompt's limits are
flagged on the page and in the log.

Setup
    pip install anthropic requests pypdf pyyaml
    export ANTHROPIC_API_KEY=sk-ant-...        (Windows: set ANTHROPIC_API_KEY=...)
    Put your reader profile in config/reader_profile.local.yaml (gitignored).
    Without it the script falls back to the generic example profile and warns.

Run
    python cards_eval.py              # Batch API (50% off). Usually done in minutes, can take longer.
    python cards_eval.py --sync       # Normal API, one call per paper. Faster, full price (still < $1).
    python cards_eval.py --resume     # Re-attach to a batch you already submitted (id saved in state.json).
    python cards_eval.py --only p07   # Run some papers only, comma-separated: --only p04,p07
    python cards_eval.py --effort high   # Thinking effort: low|medium|high|xhigh|max (default medium).
    python cards_eval.py --prompt prompts/card_v6.txt   # Another prompt file (default prompts/card_v4.txt).
    python cards_eval.py --set dev    # A set from paper_sets.yaml: dev, or held_out (lock decisions only).

Papers a site won't serve to scripts (p12, bioRxiv): download the PDF in a browser and save it as
eval/papers/<id>.pdf (gitignored); it then overrides the source.

Output (eval/out/, gitignored: paper text and cards are copyrighted or derived)
    cards_<prompt>_<effort>[_<set>].html   open on your phone, e.g. cards_v5_medium.html, cards_v4_medium_dev.html
    cards_<prompt>_<effort>[_<set>].json   raw cards, for comparing prompt versions and effort levels
    texts/                full extracted paper text, so re-runs don't re-download

Input: title, metadata, abstract, introduction, results and conclusion/discussion, found by
heading, falling back to the start, the text after the introduction and the end of the main
text (see key_sections). With v5: 6.5k-9.9k input tokens per paper, mean ~8.1k, system
prompt included.

Cost (measured, v5, effort medium, 14 papers): 108k input + 15k output tokens, about $0.37 at
list price ($2 / M input, $10 / M output), about half with the Batch API. At effort medium
Sonnet 5.5 did no thinking (~1.1k output per card); at high, v5 averaged ~1.9k thinking and
~3.1k output tokens per card (7 papers), about $0.05 per card at list.
"""

import argparse
import html
import io
import json
import re
import sys
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

import anthropic
import requests
from pypdf import PdfReader

MODEL = "claude-sonnet-5-5"
MAX_TOKENS = 16000    # Sonnet 5.5 thinks by default and thinking counts against this cap
DEFAULT_EFFORT = "medium"
# Input selection, a stand-in for spike S1's extraction (~8k input tokens in total)
# (sized so the whole request, system prompt included, lands near 8k tokens)
INTRO_MAX = 7_000     # chars of the introduction
RESULTS_MAX = 5_500   # chars of the results (or the main text right after the introduction)
CONCL_MAX = 4_500     # chars of the conclusion / discussion
FALLBACK_HEAD = 9_000  # used when no introduction heading is found
FALLBACK_TAIL = 4_500   # used when no conclusion heading is found (references cut first)
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out"
TEXT_DIR = OUT / "texts"
LOCAL_PDFS = HERE / "papers"   # eval/papers/<id>.pdf overrides the source (gitignored)
STATE_FILE = OUT / "state.json"
PROMPT_FILE = ROOT / "prompts" / "card_v4.txt"   # the M0 prompt (v7, locked, runs via v7_eval.py); --prompt overrides
SETS_FILE = HERE / "paper_sets.yaml"
PAPER_SET = "m0"      # --set; m0 is the PAPERS list below, the others come from SETS_FILE
def out_stem(effort: str) -> str:
    suffix = "" if PAPER_SET == "m0" else f"_{PAPER_SET}"
    return f"cards_{PROMPT_FILE.stem.split('_')[-1]}_{effort}{suffix}"   # cards_v5_medium.html, cards_v4_medium_dev.json
PROFILE_LOCAL = ROOT / "config" / "reader_profile.local.yaml"
PROFILE_EXAMPLE = ROOT / "config" / "reader_profile.example.yaml"
UA = {"User-Agent": "paperfeed-eval/0.1 (personal research tool)"}

# ---------------------------------------------------------------------------
# The 15 M0 test papers (retired, see paper_sets.yaml). p13-p15 were also carded in the
# pilot, so you can compare Sonnet's version against the pilot version directly.
# source: "arxiv:<id>" or "pdf:<url>"
# ---------------------------------------------------------------------------
PAPERS = [
    {"id": "p01", "field": "AI and ML",               "source": "arxiv:2501.12948"},
    {"id": "p02", "field": "Robotics",                "source": "arxiv:2410.24164"},
    {"id": "p03", "field": "Theory of computation",   "source": "arxiv:2502.17779"},
    {"id": "p04", "field": "Pure maths",              "source": "arxiv:2502.17655"},
    {"id": "p05", "field": "Applied maths",           "source": "arxiv:2210.07191"},
    {"id": "p06", "field": "Quantum",                 "source": "arxiv:2408.13687"},
    {"id": "p07", "field": "Condensed matter",        "source": "arxiv:2308.02657"},
    {"id": "p08", "field": "Astrophysics",            "source": "arxiv:2503.14738"},
    {"id": "p09", "field": "High-energy physics",     "source": "arxiv:2506.03069"},
    {"id": "p10", "field": "Chips",                   "source": "arxiv:2409.19315"},
    {"id": "p11", "field": "Space and aerospace",     "source": "pdf:https://www.nature.com/articles/s41586-023-05878-z.pdf"},
    {"id": "p12", "field": "Interfaces",              "source": "pdf:https://www.biorxiv.org/content/10.1101/2024.07.01.600583.full.pdf"},
    {"id": "p13", "field": "Physics (pilot repeat)",  "source": "arxiv:2606.04997"},
    {"id": "p14", "field": "AI (pilot repeat)",       "source": "arxiv:2601.01828"},
    {"id": "p15", "field": "Theory of computation (pilot repeat)", "source": "arxiv:2508.03961"},
]

# ---------------------------------------------------------------------------
# Card prompt (PROMPT_FILE) with the reader profile injected.
# ---------------------------------------------------------------------------
def load_reader_profile() -> str:
    import yaml
    path = PROFILE_LOCAL if PROFILE_LOCAL.exists() else PROFILE_EXAMPLE
    if path == PROFILE_EXAMPLE:
        print("WARNING: config/reader_profile.local.yaml not found; using the generic example profile.")
    prof = yaml.safe_load(path.read_text()) or {}
    lines = []
    if prof.get("strong_in"):
        lines.append("Strong in: " + ", ".join(prof["strong_in"]) + ".")
    if prof.get("physics"):
        lines.append("Physics: " + str(prof["physics"]) + ".")
    if prof.get("outside_that"):
        lines.append("Outside that: " + str(prof["outside_that"]) + ".")
    return "\n".join(lines)


OUTPUT_FORMAT = """Respond with one JSON object and nothing else, in exactly this shape:
{
  "concepts_outside_profile": ["..."],
  "tags": {"field": "...", "year": "...", "evidence": "..."},
  "hook": {"headline": "...", "line": "..."},
  "idea": "...",
  "how": "...",
  "result": "...",
  "doors": {"connects_to": ["..."], "open_questions": ["..."], "source": "..."}
}
"concepts_outside_profile" is your working list for principle 5; keep it to the ones the card actually uses."""

def system_prompt() -> str:
    card_prompt = PROMPT_FILE.read_text(encoding="utf-8").replace("{READER_PROFILE}", load_reader_profile())
    return card_prompt + "\n\n" + OUTPUT_FORMAT


SYSTEM = ""   # set in main() once --prompt is known


# ---------------------------------------------------------------------------
# Fetching and text extraction
# ---------------------------------------------------------------------------
def arxiv_metadata(arxiv_id: str) -> dict:
    r = requests.get("http://export.arxiv.org/api/query",
                     params={"id_list": arxiv_id}, headers=UA, timeout=60)
    r.raise_for_status()
    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    entry = ET.fromstring(r.text).find("a:entry", ns)
    if entry is None:
        raise RuntimeError(f"arXiv returned no entry for {arxiv_id}")
    get = lambda tag: (entry.findtext(tag, default="", namespaces=ns) or "").strip()
    authors = [a.findtext("a:name", namespaces=ns) for a in entry.findall("a:author", ns)]
    return {
        "title": re.sub(r"\s+", " ", get("a:title")),
        "abstract": re.sub(r"\s+", " ", get("a:summary")),
        "authors": ", ".join(authors[:8]) + (" et al." if len(authors) > 8 else ""),
        "published": get("a:published")[:10],
        "journal_ref": get("arxiv:journal_ref"),
        "comment": get("arxiv:comment"),
        "url": f"https://arxiv.org/abs/{arxiv_id}",
    }


def pdf_text(url: str) -> str:
    r = requests.get(url, headers=UA, timeout=120)
    r.raise_for_status()
    if b"%PDF" not in r.content[:1024]:
        raise RuntimeError(f"{url} did not return a PDF (site may block scripts). "
                           "Download it in a browser and pass it with source 'file:<path>'.")
    return extract(r.content)


def extract(pdf_bytes: bytes) -> str:
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = [(p.extract_text() or "") for p in reader.pages]
    text = "\n".join(pages)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text


def _heading(names: str) -> re.Pattern:
    # A heading line, optionally numbered ("1", "2.", "IV."), e.g. "5 Discussion", "I. INTRODUCTION".
    return re.compile(rf"^[ \t]*(?:\d{{1,2}}\.?|[IVX]{{1,4}}\.)?[ \t]*(?:{names})\b[^\n]{{0,60}}$",
                      re.I | re.M)


INTRO_H = _heading("introduction")
RESULTS_H = _heading("results?|main results|experimental results|experiments?|evaluation|findings")
CONCL_H = _heading("conclusions?|discussion|concluding remarks|summary and outlook|outlook")
# Where the main text stops: a bare end-matter heading, or the first entry of an unheaded
# reference list ("[1] A. Author, ..." or "1. Author, A. ...").
END_H = re.compile(r"^[ \t]*(?:\d{1,2}\.?|[IVX]{1,4}\.)?[ \t]*(?:references|bibliography|"
                   r"acknowledge?ments?|author contributions|methods|appendix\b[^\n]{0,60})[ \t]*:?[ \t]*$"
                   r"|^[ \t]*(?:\[1\][ \t]+\S|1\.[ \t]+[A-Z][a-z]+,[ \t]+[A-Z]\.)", re.I | re.M)
NEXT_H = re.compile(r"^[ \t]*(?:\d{1,2}\.?|[IVX]{1,4}\.)[ \t]+[A-Z][^\n]{2,60}$", re.M)


def key_sections(text: str) -> tuple[str, str]:
    """Introduction, results and conclusion/discussion from extracted PDF text.

    Stand-in for spike S1. Returns (text, how) where `how` says which parts were found by
    heading and which fell back to the head or tail of the paper.
    """
    def body_heads(rx, start=0):
        # skip table-of-contents lines, which end in a page number
        return [m for m in rx.finditer(text, start) if not re.search(r"\s\d{1,3}\s*$", m.group(0))]

    intro = [m for m in body_heads(INTRO_H) if m.start() < len(text) // 2]
    # main text stops at the first references / acknowledgements / methods heading after the intro
    # (acknowledgements followed closely by a numbered section that isn't end matter, as after
    # some maths papers' introductions, are not the end)
    def mid_paper_thanks(m):
        nxt = NEXT_H.search(text, m.end(), m.end() + 3000)
        return "acknowledg" in m.group(0).lower() and nxt and not END_H.match(nxt.group(0))
    ends = [m for m in body_heads(END_H, (intro[0].start() if intro else 0) + 1500) if not mid_paper_thanks(m)]
    main_end = ends[0].start() if ends else len(text)

    parts, how = [], []
    if intro:
        s = intro[0].start()
        nxt = [m.start() for m in NEXT_H.finditer(text, intro[0].end()) if m.start() - s > 1500]
        e = min([s + INTRO_MAX, main_end] + nxt[:1])
        parts.append(("INTRODUCTION", text[s:e]))
        how.append(f"intro {e - s}")
        head_end = e
    else:
        head_end = min(FALLBACK_HEAD, main_end)
        parts.append(("BEGINNING OF PAPER (no introduction heading found)", text[:head_end]))
        how.append(f"head fallback {head_end}")

    concl = [m for m in body_heads(CONCL_H, head_end) if m.start() < main_end]
    if concl:
        cs = concl[-1].start()
        ce = min(cs + CONCL_MAX, main_end)
        end_part = ("CONCLUSION / DISCUSSION", text[cs:ce])
        end_how = f"conclusion {ce - cs}"
    else:
        cs = max(main_end - FALLBACK_TAIL, head_end)
        ce = main_end
        end_part = ("END OF MAIN TEXT (no conclusion heading found)", text[cs:ce]) if ce - cs > 500 else None
        end_how = f"tail fallback {ce - cs}"

    # Results: from a results heading after the introduction, else the main text right after it
    # (Nature-style papers have no headings, and a results heading inside the head is already in it).
    res = [m for m in body_heads(RESULTS_H, head_end) if m.start() < cs]
    s = res[0].start() if res else head_end
    e = min(s + RESULTS_MAX, cs)
    if e - s > 500:
        parts.append(("RESULTS" if res else "MAIN TEXT AFTER THE INTRODUCTION",
                      text[s:e]))
        how.append(f"{'results' if res else 'after-intro'} {e - s}")
    if end_part:
        parts.append(end_part)
    how.append(end_how)

    return "\n\n".join(f"[{name}]\n{body.strip()}" for name, body in parts), ", ".join(how)


def load_paper(p: dict) -> dict:
    TEXT_DIR.mkdir(parents=True, exist_ok=True)
    cache = TEXT_DIR / f"{p['id']}.full.json"   # full text; selection happens per run
    if cache.exists():
        return json.loads(cache.read_text())

    kind, _, ref = p["source"].partition(":")
    local = LOCAL_PDFS / f"{p['id']}.pdf"
    if local.exists():
        kind, ref = "file", str(local)
    if kind == "arxiv":
        meta = arxiv_metadata(ref)
        time.sleep(3)  # arXiv asks for a pause between API requests
        body = pdf_text(f"https://arxiv.org/pdf/{ref}")
    elif kind == "pdf":
        meta = {"title": "", "abstract": "", "authors": "", "published": "",
                "journal_ref": "", "comment": "", "url": ref}
        body = pdf_text(ref)
    elif kind == "file":
        meta = {"title": "", "abstract": "", "authors": "", "published": "",
                "journal_ref": "", "comment": "", "url": ref}
        body = extract(Path(ref).read_bytes())
    else:
        raise ValueError(f"unknown source kind: {p['source']}")

    data = {"meta": meta, "text": body}
    cache.write_text(json.dumps(data))
    return data


def user_message(p: dict, data: dict) -> str:
    m = data["meta"]
    lines = [
        "PAPER METADATA",
        f"Title: {m['title'] or '(read it from the text)'}",
        f"Authors: {m['authors'] or '(read from the text)'}",
        f"First posted: {m['published'] or '(read from the text)'}",
        f"Journal reference: {m['journal_ref'] or 'none listed (treat as preprint unless the text shows publication)'}",
        f"Comment: {m['comment'] or '-'}",
        f"Link: {m['url']}",
        f"Feed field: {p['field']}",
        "",
    ]
    if m["abstract"]:
        lines += ["ABSTRACT", m["abstract"], ""]
    sections, _ = key_sections(data["text"])
    lines += ["KEY SECTIONS (extracted from PDF; equations may be garbled)", sections]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Model calls
# ---------------------------------------------------------------------------
def params_for(p: dict, data: dict, effort: str) -> dict:
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": user_message(p, data)}],
        "output_config": {"effort": effort},   # adaptive thinking stays on (the default)
    }


def parse_card(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in response")
    return json.loads(raw[start:end + 1])


# Word caps from the prompt (v5). Checked mechanically and shown on the card page.
WORD_CAPS = {"headline": 15, "line": 35, "idea": 80, "how": 80, "result": 80}
MAX_CONCEPTS = 3     # "the concepts the result needs, usually 2-3" (DECISIONS 2026-12-05); flagged above 3
UNIT_RE = re.compile(r"\d\s*(?:[nμmck]m|[nμmp]s|[kMGT]?Hz|[kMGT]?eV|[nmp]?J|[mk]?W|m?K|ppb|ppm|dB|σ)\b")


def limit_issues(c: dict) -> list[str]:
    h = c.get("hook", {})
    fields = {"headline": h.get("headline"), "line": h.get("line"),
              "idea": c.get("idea"), "how": c.get("how"), "result": c.get("result")}
    words = {k: len(str(v or "").split()) for k, v in fields.items()}
    issues = [f"{k} {words[k]}/{cap} words" for k, cap in WORD_CAPS.items() if words[k] > cap]
    n = len(c.get("concepts_outside_profile") or [])
    if n > MAX_CONCEPTS:
        issues.append(f"{n} flagged concepts (max {MAX_CONCEPTS})")
    headline = str(fields["headline"] or "")
    symbols = sorted({ch for ch in headline if ch in "=<>^_$\\*+~|" or (
        ord(ch) > 127 and not unicodedata.category(ch).startswith("P")
        and "LATIN" not in unicodedata.name(ch, ""))})
    if symbols:
        issues.append("headline symbols: " + " ".join(symbols))
    if UNIT_RE.search(headline):
        issues.append("headline unit: " + UNIT_RE.search(headline).group(0))
    return issues


def card_text(pid: str, msg) -> str:
    u = msg.usage
    d = getattr(u, "output_tokens_details", None)
    thinking = d.get("thinking_tokens", "?") if isinstance(d, dict) else getattr(d, "thinking_tokens", "?")
    print(f"  {pid} stop={msg.stop_reason} in={u.input_tokens} out={u.output_tokens} "
          f"(thinking {thinking})", flush=True)
    if msg.stop_reason != "end_turn":
        print(f"  {pid} WARNING: stopped on {msg.stop_reason}; the card is likely incomplete")
    return "".join(b.text for b in msg.content if b.type == "text")


def run_sync(client, papers, loaded, effort: str) -> dict:
    out = {}
    for p in papers:
        print(f"  {p['id']} -> {MODEL} (effort {effort}) ...", flush=True)
        params = params_for(p, loaded[p["id"]], effort)
        # this SDK version has no output_config argument yet, so send it as a raw body field
        output_config = params.pop("output_config")
        msg = client.messages.create(**params, extra_body={"output_config": output_config})
        out[p["id"]] = card_text(p["id"], msg)
    return out


def run_batch(client, papers, loaded, resume: bool, effort: str) -> dict:
    if resume:
        batch_id = json.loads(STATE_FILE.read_text())["batch_id"]
        print(f"Resuming batch {batch_id}")
    else:
        batch = client.messages.batches.create(requests=[
            {"custom_id": p["id"], "params": params_for(p, loaded[p["id"]], effort)} for p in papers
        ])
        batch_id = batch.id
        OUT.mkdir(exist_ok=True)
        STATE_FILE.write_text(json.dumps({"batch_id": batch_id}))
        print(f"Submitted batch {batch_id} (saved to state.json; use --resume if you stop the script)")

    while True:
        b = client.messages.batches.retrieve(batch_id)
        c = b.request_counts
        print(f"  status={b.processing_status} processing={c.processing} "
              f"succeeded={c.succeeded} errored={c.errored}", flush=True)
        if b.processing_status == "ended":
            break
        time.sleep(30)

    out = {}
    for r in client.messages.batches.results(batch_id):
        if r.result.type == "succeeded":
            out[r.custom_id] = card_text(r.custom_id, r.result.message)
        else:
            print(f"  {r.custom_id} failed: {r.result.type}")
    return out


# ---------------------------------------------------------------------------
# HTML rendering
# ---------------------------------------------------------------------------
CSS = """
body{margin:0;background:#FAFAF7;color:#16181D;font:16px/1.5 'IBM Plex Sans',system-ui,sans-serif}
main{max-width:640px;margin:0 auto;padding:20px 16px 60px}
h1{font:700 24px/1.2 'Bricolage Grotesque',system-ui,sans-serif;margin:0 0 6px}
.note{color:#5A5F6A;font-size:14px;margin:0 0 24px}
.card{background:#fff;border:1px solid #E4E4DE;border-radius:18px;padding:18px;margin:0 0 22px}
.num{font:500 12px 'IBM Plex Mono',monospace;color:#5A5F6A;letter-spacing:.04em}
.tags{font:12px 'IBM Plex Mono',monospace;color:#3B3F48;margin:6px 0 10px}
.headline{font:700 22px/1.2 'Bricolage Grotesque',system-ui,sans-serif;margin:0 0 8px}
.line{color:#3B3F48;margin:0 0 14px}
.slide{border-top:1px solid #E4E4DE;padding-top:12px;margin-top:12px}
.label{font:500 11px 'IBM Plex Mono',monospace;letter-spacing:.06em;color:#5536E6;margin:0 0 4px}
ul{margin:4px 0 8px;padding-left:20px}
.src{font-size:13px;color:#5A5F6A}
.concepts{font-size:12px;color:#5A5F6A;margin-top:10px}
.err{color:#B0245A;white-space:pre-wrap;font-size:13px}
a{color:#16181D}
"""


def esc(x) -> str:
    return html.escape(str(x or ""))


def card_html(p: dict, meta: dict, raw: str, show_limits: bool = True) -> str:
    head = f'<div class="num">{esc(p["id"].upper())} · {esc(p["field"])}</div>'
    try:
        c = parse_card(raw)
    except Exception as e:  # show the raw output so a bad card is still visible
        return (f'<section class="card">{head}<p class="err">Could not parse card: {esc(e)}\n\n'
                f'{esc(raw[:3000])}</p></section>')
    t, h, d = c.get("tags", {}), c.get("hook", {}), c.get("doors", {})
    li = lambda xs: "".join(f"<li>{esc(x)}</li>" for x in (xs or []))
    issues = limit_issues(c) if show_limits else []
    if issues:
        head += f'<p class="err">Breaks limits: {esc("; ".join(issues))}</p>'
    return f"""<section class="card">{head}
<div class="tags">{esc(t.get('field'))} · {esc(t.get('year'))} · {esc(t.get('evidence'))}</div>
<h2 class="headline">{esc(h.get('headline'))}</h2>
<p class="line">{esc(h.get('line'))}</p>
<div class="slide"><p class="label">THE IDEA</p><p>{esc(c.get('idea'))}</p></div>
<div class="slide"><p class="label">HOW IT WORKS</p><p>{esc(c.get('how'))}</p></div>
<div class="slide"><p class="label">WHAT IT SHOWS, AND ITS LIMITS</p><p>{esc(c.get('result'))}</p></div>
<div class="slide"><p class="label">WHERE IT LEADS</p>
<p><b>Connects to:</b> {esc(' · '.join(d.get('connects_to') or []))}</p>
<p><b>Open questions:</b></p><ul>{li(d.get('open_questions'))}</ul>
<p class="src">{esc(d.get('source'))} · <a href="{esc(meta.get('url'))}">paper</a></p></div>
<div class="concepts">Concepts the model flagged as new to you: {esc(', '.join(c.get('concepts_outside_profile') or []) or 'none')}</div>
</section>"""


def write_html(papers, loaded, raws, effort: str) -> Path:
    cards = "\n".join(card_html(p, loaded[p["id"]]["meta"], raws.get(p["id"], ""))
                      for p in papers if p["id"] in raws)
    pilot = " P13 to P15 were also carded in the pilot; compare them with the pilot versions."         if PAPER_SET == "m0" else ""
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper Feed · Sonnet card check</title>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:wght@700&family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body><main>
<h1>Sonnet card check</h1>
<p class="note">Prompt {esc(PROMPT_FILE.stem)} · {esc(MODEL)} · effort {esc(effort)} · key sections only · set {esc(PAPER_SET)} · {len(raws)} cards.{pilot}</p>
{cards}
</main></body></html>"""
    path = OUT / f"{out_stem(effort)}.html"
    path.write_text(page, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
def main():
    global PROMPT_FILE, SYSTEM, PAPER_SET, PAPERS
    ap = argparse.ArgumentParser()
    ap.add_argument("--sync", action="store_true", help="use the normal API instead of the Batch API")
    ap.add_argument("--resume", action="store_true", help="re-attach to the batch saved in state.json")
    ap.add_argument("--only", help="run only these paper ids, comma-separated, e.g. p07 or p04,p07")
    ap.add_argument("--effort", default=DEFAULT_EFFORT,
                    choices=["low", "medium", "high", "xhigh", "max"], help="thinking effort")
    ap.add_argument("--prompt", type=Path, default=PROMPT_FILE, help="card prompt file")
    ap.add_argument("--set", default="m0", choices=["m0", "dev", "held_out"],
                    help="paper set: m0 (default), or dev / held_out from paper_sets.yaml")
    args = ap.parse_args()

    PAPER_SET = args.set
    if PAPER_SET != "m0":
        import yaml
        PAPERS = yaml.safe_load(SETS_FILE.read_text(encoding="utf-8"))[PAPER_SET]
        if PAPER_SET == "held_out":
            print("NOTE: held_out is for lock decisions only; never iterate on it or label its cards.")

    PROMPT_FILE = args.prompt.resolve()
    if not PROMPT_FILE.exists():
        sys.exit(f"no prompt file {args.prompt}")
    SYSTEM = system_prompt()

    only = {x.strip() for x in args.only.split(",")} if args.only else None
    unknown = (only or set()) - {p["id"] for p in PAPERS}
    if unknown:
        sys.exit(f"no paper with id {', '.join(sorted(unknown))}")
    papers = [p for p in PAPERS if not only or p["id"] in only]

    print("Fetching papers ...")
    loaded, skipped = {}, []
    for p in papers:
        try:
            loaded[p["id"]] = load_paper(p)
            title = loaded[p["id"]]["meta"]["title"] or "(title from text)"
            _, how = key_sections(loaded[p["id"]]["text"])
            print(f"  {p['id']} ok  {title[:60]}\n        sections: {how} chars")
        except Exception as e:
            skipped.append(p["id"])
            print(f"  {p['id']} SKIPPED: {e}")
    papers = [p for p in papers if p["id"] in loaded]
    if not papers:
        sys.exit("nothing to run")

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    if args.sync:
        raws = run_sync(client, papers, loaded, args.effort)
    else:
        raws = run_batch(client, papers, loaded, args.resume, args.effort)

    OUT.mkdir(exist_ok=True)
    cards_json = OUT / f"{out_stem(args.effort)}.json"
    existing = json.loads(cards_json.read_text()) if cards_json.exists() else {}
    existing.update(raws)
    cards_json.write_text(json.dumps(existing, indent=2))

    print("\nLimit check:")
    for pid, raw in sorted(raws.items()):
        try:
            issues = limit_issues(parse_card(raw))
        except Exception as e:
            issues = [f"could not parse: {e}"]
        print(f"  {pid} {'; '.join(issues) or 'ok'}")

    all_papers = [p for p in PAPERS if p["id"] in existing]
    for p in all_papers:
        if p["id"] not in loaded:
            loaded[p["id"]] = load_paper(p)
    path = write_html(all_papers, loaded, existing, args.effort)
    print(f"\nWrote {path}")
    if skipped:
        print(f"Skipped (fetch failed): {', '.join(skipped)}. See the message above for each.")


if __name__ == "__main__":
    main()
