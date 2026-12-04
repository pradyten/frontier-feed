#!/usr/bin/env python3
"""
Paper Feed card-quality check: run the locked v4 card prompt through Claude
Sonnet 5.5 on 15 papers (all 12 fields) and write the cards to one HTML page
you can read on your phone.

Setup
    pip install anthropic requests pypdf pyyaml
    export ANTHROPIC_API_KEY=sk-ant-...        (Windows: set ANTHROPIC_API_KEY=...)
    Put your reader profile in config/reader_profile.local.yaml (gitignored).
    Without it the script falls back to the generic example profile and warns.

Run
    python cards_eval.py              # Batch API (50% off). Usually done in minutes, can take longer.
    python cards_eval.py --sync       # Normal API, one call per paper. Faster, full price (still < $1).
    python cards_eval.py --resume     # Re-attach to a batch you already submitted (id saved in state.json).
    python cards_eval.py --only p07   # Run a single paper (handy for re-tries).

Output (eval/out/, gitignored: paper text and cards are copyrighted or derived)
    cards.html   open on your phone
    cards.json   raw cards, for comparing prompt versions later
    texts/       extracted paper text, so re-runs don't re-download

Expected cost: about 15 papers x ~25k input tokens on Sonnet 5.5 ($2 / M input,
$10 / M output) is roughly $0.75 at list price, about half with the Batch API.
"""

import argparse
import html
import io
import json
import re
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

import anthropic
import requests
from pypdf import PdfReader

MODEL = "claude-sonnet-5-5"
MAX_TOKENS = 16000    # Sonnet 5.5 thinks by default and thinking counts against this cap
HEAD_CHARS = 70_000   # beginning of the paper: abstract, intro, method
TAIL_CHARS = 20_000   # end of the paper: results, discussion, conclusion
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "out"
TEXT_DIR = OUT / "texts"
STATE_FILE = OUT / "state.json"
PROMPT_FILE = ROOT / "prompts" / "card_v4.txt"
PROFILE_LOCAL = ROOT / "config" / "reader_profile.local.yaml"
PROFILE_EXAMPLE = ROOT / "config" / "reader_profile.example.yaml"
UA = {"User-Agent": "paperfeed-eval/0.1 (personal research tool)"}

# ---------------------------------------------------------------------------
# The 15 test papers. p13-p15 were also carded in the pilot, so you can compare
# Sonnet's version against the pilot version directly.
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
# Locked card prompt (prompts/card_v4.txt) with the reader profile injected.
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


CARD_PROMPT = PROMPT_FILE.read_text().replace("{READER_PROFILE}", load_reader_profile())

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

SYSTEM = CARD_PROMPT + "\n\n" + OUTPUT_FORMAT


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


def trim(text: str) -> str:
    if len(text) <= HEAD_CHARS + TAIL_CHARS:
        return text
    return text[:HEAD_CHARS] + "\n\n[... middle of paper omitted ...]\n\n" + text[-TAIL_CHARS:]


def load_paper(p: dict) -> dict:
    TEXT_DIR.mkdir(parents=True, exist_ok=True)
    cache = TEXT_DIR / f"{p['id']}.json"
    if cache.exists():
        return json.loads(cache.read_text())

    kind, _, ref = p["source"].partition(":")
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

    data = {"meta": meta, "text": trim(body)}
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
    lines += ["PAPER TEXT (extracted from PDF; equations may be garbled)", data["text"]]
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Model calls
# ---------------------------------------------------------------------------
def params_for(p: dict, data: dict) -> dict:
    return {
        "model": MODEL,
        "max_tokens": MAX_TOKENS,
        "system": SYSTEM,
        "messages": [{"role": "user", "content": user_message(p, data)}],
    }


def parse_card(raw: str) -> dict:
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("no JSON object in response")
    return json.loads(raw[start:end + 1])


def card_text(pid: str, msg) -> str:
    u = msg.usage
    d = getattr(u, "output_tokens_details", None)
    thinking = d.get("thinking_tokens", "?") if isinstance(d, dict) else getattr(d, "thinking_tokens", "?")
    print(f"  {pid} stop={msg.stop_reason} in={u.input_tokens} out={u.output_tokens} "
          f"(thinking {thinking})", flush=True)
    if msg.stop_reason != "end_turn":
        print(f"  {pid} WARNING: stopped on {msg.stop_reason}; the card is likely incomplete")
    return "".join(b.text for b in msg.content if b.type == "text")


def run_sync(client, papers, loaded) -> dict:
    out = {}
    for p in papers:
        print(f"  {p['id']} -> {MODEL} ...", flush=True)
        msg = client.messages.create(**params_for(p, loaded[p["id"]]))
        out[p["id"]] = card_text(p["id"], msg)
    return out


def run_batch(client, papers, loaded, resume: bool) -> dict:
    if resume:
        batch_id = json.loads(STATE_FILE.read_text())["batch_id"]
        print(f"Resuming batch {batch_id}")
    else:
        batch = client.messages.batches.create(requests=[
            {"custom_id": p["id"], "params": params_for(p, loaded[p["id"]])} for p in papers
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


def card_html(p: dict, meta: dict, raw: str) -> str:
    head = f'<div class="num">{esc(p["id"].upper())} · {esc(p["field"])}</div>'
    try:
        c = parse_card(raw)
    except Exception as e:  # show the raw output so a bad card is still visible
        return (f'<section class="card">{head}<p class="err">Could not parse card: {esc(e)}\n\n'
                f'{esc(raw[:3000])}</p></section>')
    t, h, d = c.get("tags", {}), c.get("hook", {}), c.get("doors", {})
    li = lambda xs: "".join(f"<li>{esc(x)}</li>" for x in (xs or []))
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


def write_html(papers, loaded, raws) -> Path:
    cards = "\n".join(card_html(p, loaded[p["id"]]["meta"], raws.get(p["id"], ""))
                      for p in papers if p["id"] in raws)
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Paper Feed · Sonnet card check</title>
<link href="https://fonts.googleapis.com/css2?family=Bricolage+Grotesque:wght@700&family=IBM+Plex+Mono:wght@400;500&family=IBM+Plex+Sans:wght@400;600&display=swap" rel="stylesheet">
<style>{CSS}</style></head><body><main>
<h1>Sonnet card check</h1>
<p class="note">Prompt v4 · {esc(MODEL)} · {len(raws)} cards. P13 to P15 were also carded in the pilot; compare them with the pilot versions.</p>
{cards}
</main></body></html>"""
    path = OUT / "cards.html"
    path.write_text(page, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sync", action="store_true", help="use the normal API instead of the Batch API")
    ap.add_argument("--resume", action="store_true", help="re-attach to the batch saved in state.json")
    ap.add_argument("--only", help="run a single paper id, e.g. p07")
    args = ap.parse_args()

    papers = [p for p in PAPERS if not args.only or p["id"] == args.only]
    if not papers:
        sys.exit(f"no paper with id {args.only}")

    print("Fetching papers ...")
    loaded, skipped = {}, []
    for p in papers:
        try:
            loaded[p["id"]] = load_paper(p)
            title = loaded[p["id"]]["meta"]["title"] or "(title from text)"
            print(f"  {p['id']} ok  {title[:70]}")
        except Exception as e:
            skipped.append(p["id"])
            print(f"  {p['id']} SKIPPED: {e}")
    papers = [p for p in papers if p["id"] in loaded]
    if not papers:
        sys.exit("nothing to run")

    client = anthropic.Anthropic()  # reads ANTHROPIC_API_KEY
    if args.sync:
        raws = run_sync(client, papers, loaded)
    else:
        raws = run_batch(client, papers, loaded, args.resume)

    OUT.mkdir(exist_ok=True)
    existing = json.loads((OUT / "cards.json").read_text()) if (OUT / "cards.json").exists() else {}
    existing.update(raws)
    (OUT / "cards.json").write_text(json.dumps(existing, indent=2))

    all_papers = [p for p in PAPERS if p["id"] in existing]
    for p in all_papers:
        if p["id"] not in loaded:
            loaded[p["id"]] = load_paper(p)
    path = write_html(all_papers, loaded, existing)
    print(f"\nWrote {path}")
    if skipped:
        print(f"Skipped (fetch failed): {', '.join(skipped)}. See the message above for each.")


if __name__ == "__main__":
    main()
