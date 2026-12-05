#!/usr/bin/env python3
"""
Spike S1 (#2): which text-extraction path gives the card writer the best input?

Paths compared on 20 papers (maths-heavy, Nature-style without headings, old arXiv, journal PDFs):
    html     arXiv HTML (LaTeXML), parsed here: sections, math kept as LaTeX (alttext), figcaptions
    latex    arXiv LaTeX source (e-print), read in memory: \\section, math as written, \\caption
    pypdf    pypdf text (the eval's current stand-in) + heading heuristics
    pymupdf  PyMuPDF4LLM markdown (headings from font sizes)
    docling  docling layout model, CPU, no OCR (markdown)
Per paper and path: sections found (intro / results / conclusion), equations kept as LaTeX,
captions, end matter leaking into the body, CPU seconds. Results go to docs/implementation-plan.md.

Run (downloads are cached; nothing here is committed)
    python s1_extraction.py                    # all paths that are installed
    python s1_extraction.py --paths html,latex,pypdf
Needs: requests, beautifulsoup4, lxml, pypdf; optional pymupdf4llm, docling.
Output (gitignored): backend/spikes/out/s1/ raw downloads, extracted text, results.json, results.md
"""

import argparse
import gzip
import io
import json
import re
import sys
import tarfile
import time
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
OUT = HERE / "out" / "s1"
RAW = OUT / "raw"
UA = {"User-Agent": "frontier-feed-spike/0.1 (https://github.com/pradyten/frontier-feed)"}

# id, arXiv id or journal PDF URL, why it is in the set
PAPERS = [
    ("p01", "2501.12948", "AI; results are a benchmark table"),
    ("p03", "2502.17779", "theory of computation"),
    ("p04", "2502.17655", "pure maths, very long"),
    ("p05", "2210.07191", "applied maths, 600k characters"),
    ("p06", "2408.13687", "quantum, Nature paper with Methods"),
    ("p07", "2308.02657", "condensed matter, Nature style, no headings"),
    ("p08", "2503.14738", "astrophysics, collaboration paper"),
    ("p09", "2506.03069", "high-energy physics, affiliations at the end"),
    ("p10", "2409.19315", "chips"),
    ("p13", "2606.04997", "physics, Nature style, no headings"),
    ("p14", "2601.01828", "AI"),
    ("d07", "2512.20392", "pure maths, combinatorics"),
    ("d08", "math/0211159", "classic maths, 2002, old arXiv id"),
    ("d12", "cond-mat/0506438", "classic condensed matter, 2005"),
    ("d13", "2501.14335", "interfaces, soft matter"),
    ("d15", "2509.08054", "astrophysics, LVK collaboration"),
    ("n03", "2511.19620", "astrophysics, CHIME"),
    ("p11", "https://www.nature.com/articles/s41586-023-05878-z.pdf", "journal PDF (Nature), no arXiv"),
    ("c03j", "https://www.nature.com/articles/s41467-025-59011-x.pdf", "journal PDF (Nat. Commun.)"),
    ("p12", "https://www.biorxiv.org/content/10.1101/2024.07.01.600583.full.pdf", "bioRxiv, blocks scripts"),
]

INTRO = re.compile(r"\bintroduction\b", re.I)
RESULTS = re.compile(r"\b(results?|experiments?|evaluation|findings|observations?|measurements?|main theorem|main results)\b", re.I)
CONCL = re.compile(r"\b(conclusions?|discussion|concluding|summary|outlook)\b", re.I)
END = re.compile(r"\b(references|bibliography|acknowledge?ments?|author contributions|appendix)\b", re.I)


# ---------------------------------------------------------------------------
# Downloads (cached; untrusted bytes are only ever parsed in memory)
# ---------------------------------------------------------------------------
def fetch(url: str, name: str) -> bytes | None:
    path = RAW / name
    if path.exists():
        data = path.read_bytes()
        return data or None
    RAW.mkdir(parents=True, exist_ok=True)
    try:
        r = requests.get(url, headers=UA, timeout=120, allow_redirects=True)
        data = r.content if r.status_code == 200 else b""
    except requests.RequestException:
        data = b""
    path.write_bytes(data)
    time.sleep(3)   # arXiv asks for a pause between requests
    return data or None


def get_html(aid: str) -> str | None:
    data = fetch(f"https://arxiv.org/html/{aid}", aid.replace("/", "_") + ".html")
    if not data or b"ltx_document" not in data:
        return None      # no HTML version (arXiv serves a "not available" page instead)
    return data.decode("utf-8", "replace")


def get_source(aid: str) -> bytes | None:
    return fetch(f"https://arxiv.org/e-print/{aid}", aid.replace("/", "_") + ".eprint")


def get_pdf(src: str, pid: str) -> bytes | None:
    url = src if src.startswith("http") else f"https://arxiv.org/pdf/{src}"
    data = fetch(url, pid + ".pdf")
    return data if data and data[:5] == b"%PDF-" else None


# ---------------------------------------------------------------------------
# Extractors. Each returns {"sections": [(heading, text)], "eq_latex": int, "captions": [str]}
# ---------------------------------------------------------------------------
def x_html(html: str) -> dict:
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "lxml")
    doc = soup.find(class_="ltx_document") or soup
    for junk in doc.select(".ltx_bibliography, .ltx_page_footer, .ltx_authors, .ltx_dates, nav, .ltx_TOC"):
        junk.decompose()
    eqs = 0
    for m in doc.find_all("math"):
        tex = m.get("alttext", "")
        eqs += bool(tex)
        m.replace_with(f" ${tex}$ " if tex else m.get_text(" "))
    captions = [c.get_text(" ", strip=True) for c in doc.find_all("figcaption")]
    for f in doc.find_all(["figure"]):
        f.decompose()
    sections = []
    abstract = doc.find(class_="ltx_abstract")
    if abstract:
        sections.append(("Abstract", abstract.get_text(" ", strip=True)))
        abstract.decompose()
    tops = doc.select("section.ltx_section, section.ltx_appendix")
    # main text outside any \section (Nature / PRL style: unheaded text, then perhaps "Methods")
    loose = " ".join(p.get_text(" ", strip=True) for p in doc.select(".ltx_para")
                     if not p.find_parent("section", class_=["ltx_section", "ltx_appendix"]))
    if len(loose) > 1500 or not tops:
        sections.append(("(body, no headings)", loose))
    for s in tops:
        h = s.find(re.compile("^h[1-6]$"))
        sections.append((h.get_text(" ", strip=True) if h else "(untitled)",
                         " ".join(p.get_text(" ", strip=True) for p in s.select(".ltx_para"))))
    return {"sections": sections, "eq_latex": eqs, "captions": captions}


def _tex_files(blob: bytes) -> dict:
    """{name: text} from an arXiv e-print: a gzipped tar, or a single gzipped .tex file."""
    try:
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:*") as tar:
            return {m.name: tar.extractfile(m).read().decode("utf-8", "replace")
                    for m in tar.getmembers() if m.isfile() and m.name.endswith((".tex", ".bbl"))}
    except tarfile.TarError:
        try:
            return {"main.tex": gzip.decompress(blob).decode("utf-8", "replace")}
        except OSError:
            return {"main.tex": blob.decode("utf-8", "replace")}


def _braced(s: str, i: int) -> tuple[str, int]:
    """The {...} group starting at s[i] == '{', with nested braces; returns (content, end index)."""
    depth, j = 0, i
    while j < len(s):
        if s[j] == "{" and s[j - 1] != "\\":
            depth += 1
        elif s[j] == "}" and s[j - 1] != "\\":
            depth -= 1
            if depth == 0:
                return s[i + 1:j], j + 1
        j += 1
    return s[i + 1:], len(s)


def x_latex(blob: bytes) -> dict:
    if blob[:5] == b"%PDF-":
        return {"sections": [], "eq_latex": 0, "captions": [], "error": "PDF-only submission (no source)"}
    files = _tex_files(blob)
    main = next((n for n, t in files.items() if "\\documentclass" in t and "\\begin{document}" in t), None)
    if not main:
        return {"sections": [], "eq_latex": 0, "captions": [], "error": "no main .tex file"}
    strip = lambda t: re.sub(r"(?<!\\)%.*", "", t)

    def inline(t: str, depth=0) -> str:   # resolve \input / \include from the archive
        def sub(m):
            name = m.group(2).strip()
            for cand in (name, name + ".tex"):
                for n in files:
                    if n == cand or n.endswith("/" + cand):
                        return inline(strip(files[n]), depth + 1) if depth < 5 else ""
            return ""
        return re.sub(r"\\(input|include)\s*\{([^}]*)\}", sub, t)

    text = inline(strip(files[main]))
    body = text.split("\\begin{document}", 1)[-1].split("\\end{document}", 1)[0]
    body = re.split(r"\\begin\{thebibliography\}|\\bibliography\{", body)[0]
    eqs = len(re.findall(r"(?<!\\)\$\$?[^$]+\$\$?|\\\(|\\\[|\\begin\{(equation|align|eqnarray|gather|multline)\*?\}", body))
    captions = []
    for m in re.finditer(r"\\caption\s*(\[[^\]]*\])?\s*\{", body):
        cap, _ = _braced(body, m.end() - 1)
        captions.append(re.sub(r"\s+", " ", cap).strip())
    abstract = re.search(r"\\begin\{abstract\}(.*?)\\end\{abstract\}", body, re.S)
    sections = [("Abstract", abstract.group(1).strip())] if abstract else []
    parts = list(re.finditer(r"\\section\*?\s*(\[[^\]]*\])?\s*\{", body))
    lead = body[:parts[0].start()] if parts else body
    lead = re.sub(r"\\begin\{abstract\}.*?\\end\{abstract\}", "", lead, flags=re.S)
    if len(lead.strip()) > 1500 or not parts:   # unheaded main text before the first \section
        sections.append(("(body, no headings)", lead))
    for i, m in enumerate(parts):
        head, end = _braced(body, m.end() - 1)
        nxt = parts[i + 1].start() if i + 1 < len(parts) else len(body)
        sections.append((re.sub(r"\s+", " ", head).strip(), body[end:nxt].strip()))
    return {"sections": sections, "eq_latex": eqs, "captions": captions}


CAPTION_LINE = re.compile(r"^\s*(Fig\.|Figure|FIG\.|Extended Data Fig\.)\s*\d+[.:|]", re.M)
HEADING_LINE = re.compile(r"^[ \t]*(?:\d{1,2}(?:\.\d)?\.?|[IVX]{1,4}\.)?[ \t]*([A-Z][A-Za-z ,:&-]{2,60})[ \t]*$", re.M)


def _sections_from_lines(text: str, heading_re=HEADING_LINE) -> list:
    """Split plain text on short heading-like lines that name a known section."""
    known = re.compile(INTRO.pattern + "|" + RESULTS.pattern + "|" + CONCL.pattern + "|" + END.pattern + r"|\bmethods?\b", re.I)
    cuts = [m for m in heading_re.finditer(text) if known.search(m.group(1)) and len(m.group(1).split()) <= 6]
    if not cuts:
        return [("(body, no headings)", text)]
    return [(m.group(1).strip(), text[m.end():(cuts[i + 1].start() if i + 1 < len(cuts) else len(text))])
            for i, m in enumerate(cuts)]


def x_pypdf(pdf: bytes) -> dict:
    from pypdf import PdfReader
    text = "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf)).pages)
    return {"sections": _sections_from_lines(text), "eq_latex": 0,
            "captions": [m.group(0) for m in CAPTION_LINE.finditer(text)]}


def _sections_from_markdown(md: str) -> list:
    heads = list(re.finditer(r"^#{1,4}\s+\**(.+?)\**\s*$", md, re.M))
    if not heads:
        return [("(body, no headings)", md)]
    return [(re.sub(r"[*_#]", "", m.group(1)).strip(), md[m.end():(heads[i + 1].start() if i + 1 < len(heads) else len(md))])
            for i, m in enumerate(heads)]


def x_pymupdf(pdf: bytes) -> dict:
    import pymupdf
    import pymupdf4llm
    md = pymupdf4llm.to_markdown(pymupdf.open(stream=pdf, filetype="pdf"), show_progress=False)
    return {"sections": _sections_from_markdown(md), "eq_latex": 0,
            "captions": [m.group(0) for m in CAPTION_LINE.finditer(md.replace("**", ""))]}


def x_docling(pdf: bytes, formulas: bool = False) -> dict:
    from docling.datamodel.base_models import DocumentStream, InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption
    opts = PdfPipelineOptions(do_ocr=False, do_table_structure=True, do_formula_enrichment=formulas)
    conv = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)})
    doc = conv.convert(DocumentStream(name="paper.pdf", stream=io.BytesIO(pdf))).document
    md = doc.export_to_markdown()
    eqs = len(re.findall(r"\$\$.+?\$\$", md, re.S)) if formulas else 0
    return {"sections": _sections_from_markdown(md), "eq_latex": eqs,
            "captions": [m.group(0) for m in CAPTION_LINE.finditer(md)]}


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------
def score(res: dict) -> dict:
    heads = [h for h, _ in res["sections"]]
    body_heads = [h for h in heads if not END.search(h)]
    found = lambda rx: any(rx.search(h) for h in body_heads)
    main = [(h, t) for h, t in res["sections"] if not END.search(h) and h != "Abstract"]
    leak = any(re.search(r"^\s*\[\d+\]\s+[A-Z]|^\s*References\s*$", t, re.M) for _, t in main[-2:])
    # results recoverable: a results heading, a body section between intro and conclusion (physics
    # papers name result sections by topic), or a full unheaded main text (Nature style)
    names = [h for h, _ in main]
    i_intro = next((i for i, h in enumerate(names) if INTRO.search(h)), None)
    i_concl = next((i for i, h in enumerate(names) if CONCL.search(h)), len(names))
    between = i_intro is not None and i_concl - i_intro > 1
    unheaded = sum(len(t) for h, t in main if h == "(body, no headings)") > 5000
    return {"n_sections": len(heads), "intro": found(INTRO), "results": found(RESULTS),
            "results_recoverable": found(RESULTS) or between or unheaded,
            "conclusion": found(CONCL), "headings": body_heads[:14], "eq_latex": res["eq_latex"],
            "captions": len(res["captions"]), "chars": sum(len(t) for _, t in res["sections"]),
            "end_matter_leak": leak, "no_headings": heads[-1:] == ["(body, no headings)"] or
            any(h == "(body, no headings)" for h in heads)}


def run_path(path: str, pid: str, src: str) -> dict:
    is_arxiv = not src.startswith("http")
    if path in ("html", "latex") and not is_arxiv:
        return {"status": "n/a (journal PDF)"}
    if path == "html":
        raw = get_html(src)
    elif path == "latex":
        raw = get_source(src)
    else:
        raw = get_pdf(src, pid)
    if raw is None:
        return {"status": "not available"}
    fn = {"html": x_html, "latex": x_latex, "pypdf": x_pypdf, "pymupdf": x_pymupdf, "docling": x_docling}[path]
    t0, w0 = time.process_time(), time.perf_counter()
    try:
        res = fn(raw)
    except Exception as e:   # a parser failure is a result too
        return {"status": f"error: {type(e).__name__}: {str(e)[:120]}"}
    cpu, wall = time.process_time() - t0, time.perf_counter() - w0
    (OUT / "text").mkdir(parents=True, exist_ok=True)
    (OUT / "text" / f"{pid}.{path}.txt").write_text(
        "\n\n".join(f"## {h}\n{t}" for h, t in res["sections"]), encoding="utf-8")
    return {"status": res.get("error", "ok"), "cpu_s": round(cpu, 2), "wall_s": round(wall, 2), **score(res)}


def summary(results: dict) -> str:
    paths = ["html", "latex", "pypdf", "pymupdf", "docling"]
    rows = ["| Path | Tried | Available | Intro | Results recoverable | Conclusion | Equations as LaTeX (median) "
            "| Captions (median) | End matter leaked | CPU s/paper (median / max) |", "|" + "---|" * 10]
    med = lambda xs: sorted(xs)[len(xs) // 2] if xs else "-"
    for path in paths:
        rs = [r[path] for r in results.values() if path in r]
        ok = [r for r in rs if r.get("status") == "ok"]
        if not rs:
            continue
        cpu = [r["cpu_s"] for r in ok]
        rows.append(f"| {path} | {len(rs)} | {len(ok)} | {sum(r['intro'] for r in ok)} | "
                    f"{sum(r['results_recoverable'] for r in ok)} | {sum(r['conclusion'] for r in ok)} | "
                    f"{med([r['eq_latex'] for r in ok])} | {med([r['captions'] for r in ok])} | "
                    f"{sum(r['end_matter_leak'] for r in ok)} | {med(cpu)} / {max(cpu) if cpu else '-'} |")
    per = ["| Paper | Why | " + " | ".join(paths) + " |", "|" + "---|" * (len(paths) + 2)]
    for pid, r in results.items():
        cells = []
        for path in paths:
            x = r.get(path)
            if not x:
                cells.append("not run")
            elif x.get("status") != "ok":
                cells.append(x["status"].split(":")[0])
            else:
                flags = "".join(c for c, k in (("I", "intro"), ("R", "results_recoverable"), ("C", "conclusion")) if x[k])
                cells.append(f"{flags or '-'} · eq {x['eq_latex']} · {x['cpu_s']}s")
        per.append(f"| {pid} | {r['why']} | " + " | ".join(cells) + " |")
    return "\n".join(rows + ["", "I = intro, R = results recoverable, C = conclusion found; eq = equations kept "
                                    "as LaTeX; s = CPU seconds (this machine).", ""] + per)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paths", default="html,latex,pypdf,pymupdf,docling")
    ap.add_argument("--only", help="paper ids, comma-separated")
    ap.add_argument("--summary", action="store_true", help="write results.md from results.json and stop")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    paths = args.paths.split(",")
    only = set(args.only.split(",")) if args.only else None
    results_file = OUT / "results.json"
    results = json.loads(results_file.read_text(encoding="utf-8")) if results_file.exists() else {}
    if args.summary:
        (OUT / "results.md").write_text(summary(results), encoding="utf-8")
        print(summary(results))
        return
    for pid, src, why in PAPERS:
        if only and pid not in only:
            continue
        for path in paths:
            r = run_path(path, pid, src)
            results.setdefault(pid, {"src": src, "why": why})[path] = r
            OUT.mkdir(parents=True, exist_ok=True)
            results_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
            flags = "".join(k[0].upper() for k in ("intro", "results", "conclusion") if r.get(k))
            print(f"  {pid:5} {path:8} {r['status'][:40]:40} sections {flags or '-':3} eq {r.get('eq_latex', '-')} "
                  f"cap {r.get('captions', '-')} cpu {r.get('cpu_s', '-')}s", flush=True)


if __name__ == "__main__":
    main()
