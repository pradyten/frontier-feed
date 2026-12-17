"""PDF text and key sections (S1's fallback path): arXiv PDF-only submissions and open-access
journal PDFs. pypdf (BSD-3-Clause) with heading heuristics.

Moved from eval/cards_eval.py (M0/V7, #24), unchanged, so the nightly job and the eval share one
implementation (#57). `pdf_bytes_text` was `cards_eval.extract`.
"""

from __future__ import annotations

import io
import re
import time

# Input selection (~8k input tokens in total, as in the card eval). Reason: the card's content
# slides need intro, results and conclusion; more costs tokens the card can't use. Tuned by:
# span-check failures that cite text cut off here.
INTRO_MAX = 7_000     # chars of the introduction
RESULTS_MAX = 5_500   # chars of the results (or the main text right after the introduction)
CONCL_MAX = 4_500     # chars of the conclusion / discussion
FALLBACK_HEAD = 9_000  # used when no introduction heading is found
FALLBACK_TAIL = 4_500   # used when no conclusion heading is found (references cut first)


def pdf_bytes_text(pdf_bytes: bytes, max_pages: int | None = None, give_up_at: float | None = None,
                   clock=time.monotonic) -> str:
    """Text of a PDF, page by page. The nightly job bounds the work (#57): at most `max_pages`
    pages, and no new page past `give_up_at` (a clock() value); the pages read so far are kept.
    The eval calls it without limits, as before. A single pathological page can still take long
    inside pypdf; the download cap (cards.night.pdf_max_bytes) and pypdf's own limits bound that."""
    from pypdf import PdfReader
    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages = []
    for i, page in enumerate(reader.pages):
        if (max_pages is not None and i >= max_pages) or (give_up_at is not None and clock() > give_up_at):
            break
        pages.append(page.extract_text() or "")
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
