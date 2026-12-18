"""Text extraction (settled by S1, #2): arXiv HTML first, then the LaTeX source; journal papers
not on arXiv through their JATS XML (PubMed Central, via Europe PMC; #57); PDFs go through pypdf
with heading heuristics (`pdf.py`); else abstract only. The order lives in `fulltext.py`.

Each extractor returns {"sections": [(heading, text)], "eq_latex": int, "captions": [str]}.
`key_sections` then picks the introduction, the results and the conclusion, so the card sees the
results (requirements §8 step 9). Moved from backend/spikes/s1_extraction.py.
"""

from __future__ import annotations

import gzip
import io
import re
import tarfile

INTRO = re.compile(r"\bintroduction\b", re.I)
RESULTS = re.compile(r"\b(results?|experiments?|evaluation|findings|observations?|measurements?|"
                     r"main theorem|main results)\b", re.I)
CONCL = re.compile(r"\b(conclusions?|discussion|concluding|summary|outlook)\b", re.I)
END = re.compile(r"\b(references|bibliography|acknowledge?ments?|author contributions|appendix|"
                 r"methods|supplementary)\b", re.I)
UNHEADED = "(body, no headings)"

# Characters per part; together ~17k characters, about the ~8k-token input the card eval used.
# Reason: enough for the card's three content slides; longer inputs cost more per card.
# Tuning signal: span-check failures that cite text cut off by these limits.
INTRO_MAX, RESULTS_MAX, CONCL_MAX = 7_000, 5_500, 4_500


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


def _local(el) -> str:
    from lxml import etree
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def _swap_for_text(el, text: str) -> None:
    """Replace an element by plain text, keeping the text that follows it (its tail)."""
    parent = el.getparent()
    if parent is None:
        return
    joined = text + (el.tail or "")
    prev = el.getprevious()
    if prev is not None:
        prev.tail = (prev.tail or "") + joined
    else:
        parent.text = (parent.text or "") + joined
    parent.remove(el)


def _text(el) -> str:
    return re.sub(r"\s+", " ", "".join(el.itertext())).strip()


def x_jats(xml: bytes | str) -> dict:
    """JATS XML (PubMed Central's full-text format, served by Europe PMC's fullTextXML), shaped like
    the other extractors. Formulas keep their LaTeX (`tex-math`) when the XML has it; figures and
    tables become their captions; the reference list sits in <back> and is never read."""
    from lxml import etree
    parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True, huge_tree=False)
    root = etree.fromstring(xml.encode("utf-8") if isinstance(xml, str) else xml, parser)
    if root is None:
        return {"sections": [], "eq_latex": 0, "captions": [], "error": "unparsable XML"}
    eqs = 0
    for f in [e for e in root.iter() if _local(e) in ("inline-formula", "disp-formula")]:
        tex = next((t for t in f.iter() if _local(t) == "tex-math"), None)
        if tex is not None and _text(tex):
            eqs += 1
            _swap_for_text(f, f" ${_text(tex)}$ ")
        else:
            _swap_for_text(f, " " + _text(f) + " ")
    captions = []
    for fig in [e for e in root.iter() if _local(e) in ("fig", "table-wrap", "supplementary-material")]:
        cap = next((c for c in fig.iter() if _local(c) == "caption"), None)
        if cap is not None and _text(cap):
            captions.append(_text(cap))
        _swap_for_text(fig, " ")
    sections = []
    front = next((e for e in root.iter() if _local(e) == "article-meta"), None)
    abstract = None
    if front is not None:
        abstracts = [e for e in front.iter() if _local(e) == "abstract"]
        abstract = next((a for a in abstracts if not a.get("abstract-type")), abstracts[0] if abstracts else None)
    if abstract is not None and _text(abstract):
        sections.append(("Abstract", _text(abstract)))
    body = next((e for e in root.iter() if _local(e) == "body"), None)
    if body is None:
        return {"sections": sections, "eq_latex": eqs, "captions": captions, "error": "no body"}
    tops = [c for c in body if _local(c) == "sec"]
    loose = " ".join(_text(c) for c in body if _local(c) == "p")
    if len(loose) > 1500 or not tops:
        sections.append((UNHEADED, loose))
    for sec in tops:
        title = next((c for c in sec if _local(c) == "title"), None)
        paras = [_text(p) for p in sec.iter() if _local(p) == "p"]
        sections.append((_text(title) if title is not None else "(untitled)", " ".join(x for x in paras if x)))
    return {"sections": sections, "eq_latex": eqs, "captions": captions}


def abstract_of(sections: list) -> str:
    """The extracted abstract, if the extractor found one."""
    return next((t.strip() for h, t in sections if h == "Abstract" and t.strip()), "")


def key_sections(sections: list) -> tuple[str, str, bool]:
    """(text, how, has_results) from extracted sections. Results are a results heading, else the
    body sections between the introduction and the conclusion (physics papers name result
    sections by topic), else the unheaded main text after its opening (Nature style)."""
    main = [(h, t) for h, t in sections if h != "Abstract" and not END.search(h) and t.strip()]
    if not main:
        return "", "no sections", False
    names = [h for h, _ in main]
    i_intro = next((i for i, h in enumerate(names) if INTRO.search(h)), None)
    i_concl = next((i for i in range(len(names) - 1, -1, -1) if CONCL.search(names[i])), None)
    parts, how = [], []
    unheaded = next((t for h, t in main if h == UNHEADED), "")
    if i_intro is not None:
        parts.append(("INTRODUCTION", main[i_intro][1][:INTRO_MAX]))
        how.append("intro")
    else:
        head = unheaded or main[0][1]
        parts.append(("BEGINNING OF PAPER", head[:INTRO_MAX]))
        how.append("head")
    lo = (i_intro + 1) if i_intro is not None else 1
    hi = i_concl if i_concl is not None and i_concl >= lo else len(main)
    res = [main[i] for i in range(lo, hi) if RESULTS.search(names[i])] or \
          [main[i] for i in range(lo, hi) if names[i] != UNHEADED]
    if res:
        parts.append(("RESULTS", " ".join(t for _, t in res)[:RESULTS_MAX]))
        how.append("results" if RESULTS.search(res[0][0]) else "body sections")
    elif len(unheaded) > INTRO_MAX + 1500:
        parts.append(("MAIN TEXT (continued)", unheaded[INTRO_MAX:INTRO_MAX + RESULTS_MAX]))
        how.append("unheaded main text")
    if i_concl is not None and i_concl != i_intro:
        parts.append(("CONCLUSION / DISCUSSION", main[i_concl][1][:CONCL_MAX]))
        how.append("conclusion")
    text = "\n\n".join(f"[{n}]\n{t.strip()}" for n, t in parts)
    return text, ", ".join(how), len(parts) > 1 and how[1] != "head"


# ---- Stated limitations (#38) -----------------------------------------------------------------
# A paper's own limitations often sit in a section key_sections doesn't pick (a "Limitations"
# section after the conclusion, or in an appendix). The claims check reads it; the card writer's
# input is unchanged.
LIMITS = re.compile(r"\b(limitations?|caveats?|threats to validity|weaknesses)\b", re.I)
LIMITS_MAX = 3_000
# A limitations heading line in pypdf text: optional numbering ("6", "6.1", "A.2", "VI."), at most
# a few more words ("Limitations and future work").
LIMITS_LINE = re.compile(r"^[ \t]*(?:(?:\d{1,2}|[A-H])(?:\.\d{1,2})*\.?|[IVX]{1,4}\.)?[ \t]*"
                         r"(?:[A-Za-z]+[ \t]+){0,3}(?:limitations?|caveats?|threats to validity)"
                         r"(?:[ \t]+[A-Za-z]+){0,4}[ \t]*:?[ \t]*$", re.I | re.M)
NEXT_HEAD = re.compile(r"^[ \t]*(?:(?:\d{1,2}|[A-H])(?:\.\d{1,2})*\.?|[IVX]{1,4}\.)[ \t]+[A-Z][^\n]{2,60}$"
                       r"|^[ \t]*(?:references|bibliography|acknowledge?ments?)[ \t]*$", re.M | re.I)


def _already_in(text: str, key_text: str) -> bool:
    probe = " ".join(text.split())[:200]
    return bool(probe) and probe in " ".join(key_text.split())


def limitations_text(sections: list, key_text: str = "", max_chars: int = LIMITS_MAX) -> str:
    """The paper's limitations section(s) from extracted sections, when they aren't already in the
    key sections; "" when there are none."""
    parts = [f"{h}\n{t.strip()}" for h, t in sections
             if h != "Abstract" and LIMITS.search(h) and t.strip() and not _already_in(t, key_text)]
    return "\n\n".join(parts)[:max_chars]


def limitations_from_text(text: str, key_text: str = "", max_chars: int = LIMITS_MAX) -> str:
    """The same for plain text (pypdf): from a limitations heading line to the next heading."""
    for m in LIMITS_LINE.finditer(text):
        nxt = NEXT_HEAD.search(text, m.end() + 200)
        body = text[m.end():nxt.start() if nxt else m.end() + max_chars].strip()
        if len(body) > 150 and not _already_in(body, key_text):
            return f"{m.group(0).strip()}\n{body}"[:max_chars]
    return ""
