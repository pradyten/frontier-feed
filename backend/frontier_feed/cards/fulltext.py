"""Full text for the card stage, in the order S1 settled (#2, DECISIONS 2026-12-05):
arXiv HTML -> arXiv LaTeX source -> JATS XML (journal papers in PubMed Central, via Europe PMC;
#57) -> PDF through pypdf (arXiv PDF-only submissions, open-access journal PDFs) -> abstract only.

Network only; no model calls. Every failure is counted by path and error class (never a URL's
params or any text) and the next path is tried, so one bad paper never stops the night.

Endpoints:
- arXiv: https://arxiv.org/html/<id>, /e-print/<id>, /pdf/<id> (as in eval/v7_eval.py).
- Europe PMC full text: https://www.ebi.ac.uk/europepmc/webservices/rest/<PMCID>/fullTextXML
  (open-access PMC articles; checked against Europe PMC's REST client code, 2026-12-17). The PMCID
  comes from OpenAlex (`ids.pmcid`).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

from ..http import describe
from . import extract, pdf

ARXIV = "https://arxiv.org"
EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"


@dataclass
class Text:
    key_text: str          # extract.key_sections output; "" when abstract only
    path: str              # html | latex | jats | pypdf | abstract
    how: str               # which parts key_sections found
    abstract: str = ""     # the extractor's abstract, when it found one
    limits_text: str = ""  # the paper's limitations section when key_text lacks it (#38's check)

    @property
    def abstract_only(self) -> bool:
        return self.path == "abstract"


def _from_sections(sections: list, path: str) -> Text | None:
    text, how, ok = extract.key_sections(sections)
    return Text(text, path, how, extract.abstract_of(sections), extract.limitations_text(sections, text)) if ok else None


def fetch(http, paper: dict, stats: Counter, give_up_at: float | None = None,
          limits: dict | None = None, clock=None) -> Text | None:
    """paper: arxiv_id, pmcid, oa_pdf_url, abstract. None when there is no text and no abstract.
    limits: config cards.night (pdf_max_bytes, pdf_max_pages, xml_max_bytes); downloads stop past
    them, and pypdf stops between pages past `give_up_at`."""
    lim = limits or {}
    clock = clock or getattr(http, "clock", None) or __import__("time").monotonic   # give_up_at's clock
    ax = paper.get("arxiv_id")
    kw = {"give_up_at": give_up_at}

    def attempt(path: str, fn):
        try:
            got = fn()
        except Exception as e:                       # noqa: BLE001 - try the next path
            stats[f"extract_error:{path}:{describe(e)}"] += 1
            return None
        if got is None:
            stats[f"extract_unusable:{path}"] += 1
        return got

    def html():
        page = http.get(f"{ARXIV}/html/{ax}", **kw)
        return _from_sections(extract.x_html(page)["sections"], "html") if "ltx_document" in page else None

    def latex():
        blob = http.get(f"{ARXIV}/e-print/{ax}", expect_bytes=True, max_bytes=lim.get("source_max_bytes"), **kw)
        return _from_sections(extract.x_latex(blob)["sections"], "latex") if blob else None

    def jats():
        xml = http.get(f"{EUROPE_PMC}/{paper['pmcid']}/fullTextXML", expect_bytes=True,
                       max_bytes=lim.get("xml_max_bytes"), **kw)
        return _from_sections(extract.x_jats(xml)["sections"], "jats")

    def pdf_path(url):
        def run():
            blob = http.get(url, expect_bytes=True, max_bytes=lim.get("pdf_max_bytes"), **kw)
            if b"%PDF" not in blob[:1024]:
                return None
            raw = pdf.pdf_bytes_text(blob, lim.get("pdf_max_pages"), give_up_at, clock)
            text, how = pdf.key_sections(raw)
            return Text(text, "pypdf", how, limits_text=extract.limitations_from_text(raw, text)) if text.strip() else None
        return run

    steps = []
    if ax:
        steps += [("html", html), ("latex", latex)]
    if paper.get("pmcid"):
        steps.append(("jats", jats))
    if ax:
        steps.append(("pypdf", pdf_path(f"{ARXIV}/pdf/{ax}")))
    elif (paper.get("oa_pdf_url") or "").startswith("https://"):
        steps.append(("pypdf", pdf_path(paper["oa_pdf_url"])))
    for path, fn in steps:
        got = attempt(path, fn)
        if got:
            stats[f"extracted:{path}"] += 1
            return got
    if (paper.get("abstract") or "").strip():
        stats["extracted:abstract"] += 1
        return Text("", "abstract", "abstract only")
    stats["extract_failed"] += 1
    return None
