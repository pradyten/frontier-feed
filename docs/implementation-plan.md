# Implementation plan

Engineering choices for M1 onwards. The product channel reviews this against `requirements.md`.
Sections are added as the spikes and tests finish; #5 completes the plan (schemas, API, Android
architecture, build order).

---

## Card stage (V7, #24)

Real M1 code in `backend/frontier_feed/cards/`; `eval/v7_eval.py` runs it on the paper sets.

**Locked 2026-12-06 (#45).** Held-out: 16/20 kept, 1 of 595 sentences unsupported, $0.071 per kept
card (≈ 8.4–9.4 cards/day at $25; ≈ 10–11 with the checks on the Batch API, estimated). The Opus
judge preferred the unchecked T1 cards on stated limitations; that gap is #38's (cited limitations,
plus a note when claims outrun evidence), required before cards reach the phone.
- **M1 note:** run the trim, hook check and gate as batches in the nightly job (they ran
  synchronously in the eval); it halves their cost and doesn't change which cards are kept.

| Module | Does |
|---|---|
| `extract.py` | S1 extractors (arXiv HTML, LaTeX source) moved from the spike; `key_sections` picks introduction, results (a results heading, else the body sections between introduction and conclusion, else the unheaded main text) and conclusion |
| `context.py` | Concept picks (Haiku, "the concepts the result needs, usually 2–3", capped at 3) and Wikipedia lead sections, matched by Haiku and cached per concept (T1) |
| `concept_state.py` | Reads the concept state stub `config/concept_state.local.yaml` (gitignored; example committed). new → full, learning → reminder, familiar → skip; unlisted = new |
| `evidence.py` | Evidence level from metadata (journal ref, a non-arXiv DOI, a journal venue → peer-reviewed; else preprint) |
| `documents.py` | Citations documents: paper key sections + abstract, metadata, commentary, one per background concept; fills the prompt's placeholders |
| `parse.py` | Labelled lines → fields → sentences with their citations; `EXPLAINS` (concept @ slide) for the concept tracker; the JSON slide shape |
| `checks.py` | Span check; uncited-sentence rule; quality gate; outcome and rewrite reasons |

### Choices worth knowing
- **Model calls are injected** (`ask(system, body, schema)`), so the checks are unit-tested
  without the API, and the caller picks the model and counts tokens.
- **Uncited-sentence rule:** the hook is one slide (headline + line). An uncited sentence is
  checked against the de-duplicated citations of its slide's other sentences. If supported, it
  takes them (marked `inherited`). Otherwise it is deleted, and so is a sentence on a slide with
  no citations. A checked field left empty (e.g. a deleted headline) fails the card.
- **Checker answers missing an item** are re-asked once, for the missing items only. An item still
  missing fails the card (span check) or deletes the sentence (uncited rule). Unsure never passes.
- **"Partial" passes the span check,** as in T2. Only "not supported" or "not checked" fail.
- **The gate runs even when the faithfulness checks failed,** so a rewrite gets every reason at once.
- **Gate checks (#40, #43):**
  - **(a) Hook:** Opus at effort low checks the headline and line only. It fails a hook the reader
    can't follow, including one with an undefined term or notation in it. Haiku and Sonnet agreed
    with the Opus judge on hooks only 48% of the time, always on the strict side.
  - **(b) Understood:** Haiku checks whether the whole card conveys what was found and why. It
    agreed with the Opus judge 83% of the time, against Sonnet's 32%, at 1/14 of the cost.
  - Both checks see the paper's metadata and abstract, as the judge does.
  - Undefined terms in the body are rewrite hints, and their count is logged per card. The
    rewrite is told to cut them or replace them with plain words, and to explain only the
    concepts the result needs.
- **Word caps (#43):**
  - A slide may run over its cap by `cards.cap_tolerance` (starting at +15%).
  - Beyond that, Haiku trims the slide to its cap. It may only shorten or drop sentences, never
    merge them, so each kept sentence keeps its own citations.
  - Shortened sentences are span-checked again. One that fails goes back to its original text.
  - Only a slide still over the tolerance after the trim fails the card.
- **Budget pacing is monthly (#43; M1 pipeline work):**
  - Each night's card budget is (cap − spent this month) ÷ nights left, so light days carry
    over to heavy ones.
  - A per-night ceiling (config, starting at 3× the even share) stops one night from spending
    the month.
  - Fixed costs (triage, checks) come out first; the rest decides how many cards are written.
- **Concept limit:** `cards_eval.py`'s limit check now flags more than 3 concepts (was 2).

## Ingestion, filters, triage and prior score (spike S4, #28)

Real M1 code in `backend/frontier_feed/`; the spike runner is `backend/spikes/s4_selection.py`.
Results (volumes, owner verdict) are in the S4 report on #28; this section records the engineering.

**Superseded in part by DECISIONS 2026-12-05 (selection, proven lane):** the triage here scores
importance on day 0 and takes the field from the model. In M1, firehose triage becomes mainly a
junk filter, the field comes from metadata, and hype moves to the card stage. Ingestion, merge,
free filters, the curated lane and the batch plumbing carry over; S5 sets the rest.

### Module layout
| Module | Stage |
|---|---|
| `ingest/arxiv.py` | arXiv firehose via OAI-PMH, `arXivRaw` format; id lookups via the arXiv API |
| `ingest/openalex.py` | journal firehose (list + filter, cursor paging, seeded `sample`), free single-DOI lookups, usage metering from `meta.cost_usd` |
| `ingest/feeds.py` | curated tiers 1, 2, 4: RSS/Atom with paging, Nature's HTML archive, paper-link extraction |
| `ingest/community.py` | tier 5: Hugging Face Daily Papers, Hacker News (Algolia) |
| `ingest/crossref.py` | retraction check (`updated-by` type retraction/withdrawal); reference lists (APS *Physics*) |
| `ingest/semantic_scholar.py` | related papers for triage (recommendations, else references); missing abstracts |
| `merge.py` | exact-key merge (arXiv ID, DOI, OpenAlex ID) with union-find |
| `filters.py` | free filters, link freshness, the community nomination rule, lane |
| `triage.py` | Haiku triage on the Batch API with a JSON-schema structured output |
| `prior.py` | composite, capped signal bonus, hype penalty, reject rule |
| `http.py` | one polite client: per-host intervals, retries on 429/5xx, disk cache, secrets redacted |
| `config/pipeline.yaml` | every weight, threshold, source and field mapping, each with its reason |

### Choices worth knowing
- **arXiv "new in the window" = v1 date in the window.** OAI datestamps are the last metadata
  change and the `arXiv` format's `<created>` is the latest version's date (a 2011 paper showed
  a 2026 date), so the harvest uses `arXivRaw` (every version's date). A backfill harvests
  datestamps from the window's start **up to the run date**: a paper revised after the window
  carries a later stamp (S4's first run stopped 4 days after the window and missed them). The
  nightly job harvests the previous day's stamps and keeps v1 papers.
- **Several outlets covering one paper count as one signal** (requirements §4): the bonus is the
  strongest tier's, then capped; never a sum over outlets.
- **Retractions:** OpenAlex lists drop retracted works by default; every other DOI (curated
  lookups, arXiv papers with a DOI) is checked at Crossref (`updated-by` retraction/withdrawal).
- **Batch IDs:** `custom_id` is the item key when short, a hash when long (the API allows 64
  characters); triage rows carry their batch ID so a re-collected batch is never counted twice.
- **Commentary links are filtered by age** (`link_max_age_days`, start 180). Commentary cites
  background papers too; only a recent linked paper gets the signal. Older ones are counted
  ("linked old") and left to the classics job.
- **APS *Physics* pages refuse scripts (403)**, so its covered paper comes from the article's
  Crossref reference list. A Synopsis cites only the covered paper.
- **Nature has no type-specific RSS**; News & Views and Research Highlights come from the HTML
  archive listing (`/nature/articles?type=...`).
- **OpenAlex can't group by date**: daily counts are one `per_page=1` call per day.
- **Secrets never reach logs or the cache**: keys are stripped from cache keys and log lines, and
  `httpx`'s own request logging (which prints full URLs) is kept at WARNING.
- **SDK:** the installed `anthropic` 0.76 has no typed `output_config`; batch request dicts pass
  it through unchanged (checked by serialising the body). Upgrade the SDK in M1's requirements.
- **Triage needs no reader profile**: "interesting" is judged field-neutrally, so the triage
  prompt carries nothing personal.

## Text extraction (spike S1, #2)

**Decision: arXiv HTML first, LaTeX source second, pypdf for PDFs.** Our own parser for the
LaTeXML HTML that arXiv publishes; the paper's LaTeX source when there is no HTML or the conversion
failed; pypdf with heading heuristics for PDF-only arXiv submissions and open-access journal PDFs;
abstract only otherwise. No ML PDF parser in the nightly job.

### What was compared
20 papers across fields (`backend/spikes/s1_extraction.py`; outputs gitignored). The set
includes very long maths papers (p04 312k characters, p05 610k), Nature- and PRL-style papers
with no section headings (p07, p09, p13), a PDF-only arXiv submission (p07), old arXiv ids
(math/0211159, cond-mat/0506438), two Nature-family journal PDFs and a bioRxiv preprint.

| Path | Available (of 20) | Intro found | Results recoverable | Conclusion found | Equations as LaTeX (median) | Captions (median) | End matter leaked | CPU s/paper (median / max) |
|---|---|---|---|---|---|---|---|---|
| arXiv HTML (own parser, bs4 + lxml) | 16 | 14 | 16 | 10 | 1365 | 14 | 0 | 0.8 / 10.6 |
| arXiv LaTeX source (in memory) | 16 | 14 | 16 | 10 | 1167 | 9 | 0 | 0.06 / 0.5 |
| pypdf (current eval stand-in) | 19 | 14 | 10 | 11 | 0 | 4 | 2 | 2.8 / 52 |
| PyMuPDF4LLM 2.2 (layout model) | 19 | 14 | 17 | 11 | 0 | 4 | 0 | 592 / 2288 |
| docling 2.156 (layout model, CPU) | not measured | | | | | | | |

"Results recoverable": a results heading, or a body section between introduction and conclusion
(physics papers name result sections by topic), or a full unheaded main text (Nature style).
"Conclusion found" is low for every path because maths papers have no conclusion section. CPU
times are from a 12-core laptop, not measured on the GitHub Actions runner (4 vCPU). The HTML path
needs about a second per paper, so 30 papers a night is trivial on any runner; the layout-model
parsers would be slower still on 4 vCPUs.

### Findings
- **arXiv HTML is the best input.** 16 of the 17 arXiv papers had it, old ids included (arXiv has
  back-filled HTML). Text is clean, every formula keeps its LaTeX in the `alttext` attribute
  (`$\Lambda=2.14\pm 0.02$`), figure captions come from `figcaption`, sections are explicit, and the
  bibliography is a separate element, so references never leak into the body. LaTeXML conversion
  errors were negligible: one `ltx_ERROR` in each of 2 papers, out of thousands of formulas.
- **Nature/PRL-style papers** have no `\section` for the main text (it sits before "Methods" or
  the supplement). The parser must keep text outside any section; the first version of the
  spike dropped it, which would have lost p09's and p13's whole main text.
- **LaTeX source** has the same coverage and structure and is 10× faster, but the text still holds
  raw TeX (`\%`, `\cite`, authors' own macros), which LaTeXML has already resolved in the HTML.
  Use it only as a fallback.
- **PDF-only arXiv submissions exist** (p07: no HTML, and its "source" is the PDF itself), so a
  PDF path is still needed, as it is for journal papers.
- **pypdf** is fast and licence-clean (BSD) but loses structure (results recoverable in 10 of 19),
  mangles subscripts and joins words (`andpthr`, `εd/εd+2`), and keeps no LaTeX. The heading
  heuristics in `eval/cards_eval.py` (`key_sections`) are the right companion for it.
- **PyMuPDF4LLM 2.x** finds structure well (17 of 19) but now runs an ML layout model by default:
  150–2,300 CPU-seconds per paper, too slow for a nightly batch on a 4-vCPU runner, and it is
  **AGPL** (may run on the server, never vendored). Plain PyMuPDF text without the layout model
  was not tested.
- **docling** needs a 1.7 GB environment (PyTorch) and was stopped by the machine for memory
  pressure before finishing a paper, so it has no numbers here. Given the size and the measured
  cost of the comparable PyMuPDF layout model, it is not a candidate for the nightly job.
- **bioRxiv** blocks scripted downloads (p12): such papers get abstract only, or the JATS XML route
  below when it exists.
- **Not tested, by design:** GROBID (Apache-2.0, but a Java service with ML models), marker (GPL
  code, model weights under a non-commercial licence), Nougat (slow, GPU).

### Section selection for the card (about 8k tokens)
- **Structured papers:** abstract, introduction, the sections between introduction and conclusion
  (the results, trimmed to fit), conclusion or discussion. Methods, appendices, acknowledgements
  and the bibliography are left out by element, not by text patterns.
- **Unheaded main text:** the whole unheaded body is the main text; take its start (context), its
  middle (results) and its end (discussion) within the budget. "Methods" stays out.
- **Maths papers:** the introduction usually states the main theorems; add the proof-sketch
  section when there is one ("A sketch of the proof" in p04), never the proofs.
- Equations stay inline as LaTeX for the card writer and for maths rendering (S3); captions are
  kept for the key-figure step.

### Licences
- Our HTML and LaTeX parsing: our own code on BeautifulSoup (MIT) and lxml (BSD).
- pypdf: BSD. PyMuPDF / PyMuPDF4LLM: AGPL (not used). docling: MIT (not used, cost).
- **PaperScroll is no longer MIT.** From version 0.6.0 it is source-available under the PolyForm
  Strict License (reading allowed; changing it or building on it is not). Only versions up to
  0.5.2 are MIT. The spike only read 0.5.2's `fulltext.py` for the approach (LaTeXML class names,
  `alttext`, JATS for PubMed Central and bioRxiv); no code was copied. `architecture-brief.md`
  still calls it MIT; see #2 for the correction.

### Open for M1
- Journal open-access papers via Unpaywall: PDF through pypdf; PubMed Central JATS XML when
  available (structured like the HTML route). Not measured in this spike.
- Check LaTeXML conversion quality per paper (`ltx_ERROR` count) and fall back to the LaTeX
  source above a threshold.

## Repo tooling: hard-rule hooks and CI (#29)

- **One script, three triggers.** `scripts/check_staged.py` uses only the standard library, so a
  hook never needs an install. The git hook, the Claude Code hook and CI all call it, so the
  three can't drift apart.
- **Its forbidden-path list repeats `.gitignore`'s "never commit" entries** on purpose:
  `.gitignore` is bypassed by `git add -f`. Add new never-commit paths to both.
- **Secret patterns:** known key formats, private-key blocks, and `*_API_KEY` / `*_TOKEN` /
  `*_SECRET` / `PASSWORD` set to a literal. The script never prints the matched text.
- **Prompt rule:** the PR description needs an `## Eval summary` heading followed by content. Any
  eval counts (the card eval, or the one named in the issue); the section says which.
- **Each commit is checked on its own** in CI, so a file added and then deleted later in the
  same PR is still caught: it would stay in the public history.
- **`data/` is anchored to the repo root** in both `.gitignore` and the check. App data lives
  there; a code package named `data` (the usual Android layer) must stay committable.
- **Python wrapper:** `scripts/check_staged.sh` picks `python3` or `python`, so the hooks work on
  Windows (Git Bash), macOS and Linux.
