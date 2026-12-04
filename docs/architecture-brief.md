# Architecture brief

Written by the product channel for Claude Code. For each component: what is settled, what is
open, the options worth testing, and how to choose. Claude Code runs the spikes, makes the
code-level choices, and writes `docs/implementation-plan.md`, which the product channel reviews
against `requirements.md` before M1 starts.

Status key: **Settled** = decided, build it. **Open** = choose via the named spike or in the
implementation plan.

---

## Spikes (run before writing the implementation plan)

| ID | Question | Method | Choose by |
|---|---|---|---|
| S0 | Does the v4 prompt hold on Sonnet? (= M0) | `eval/cards_eval.py` on the 15-paper set | Faithfulness pass rate; owner skim of ~10 cards |
| S1 | Which text-extraction path gives the card writer the best input? | Run arXiv HTML, LaTeX source and 2–3 PDF parsers on ~20 papers across fields, incl. maths-heavy and journal PDFs | Equations preserved (as LaTeX), section boundaries detected, figure captions kept, CPU time on a small VPS, licence |
| S2 | Which local embedding model? | 2–3 small models; test near-duplicate detection (preprint vs journal version) and related-paper retrieval on a labelled sample | Accuracy on both tasks, CPU speed, memory |
| S3 | Server-side maths to SVG | Render a sample of real paper equations | Correctness, speed, SVG size |

S1 candidates: arXiv HTML (LaTeXML output), arXiv LaTeX source, pypdf (baseline, BSD),
docling (MIT), GROBID (Apache-2.0), marker, PyMuPDF. Check every licence before adopting:
AGPL/GPL tools can be run on the server but must not be vendored into this MIT repo.
PaperScroll (MIT) already does arXiv HTML figure extraction and OpenAlex enrichment; read it first.

---

## Components

### 1. Ingestion (Settled, details open)
- Sources and signals as in `requirements.md` §4, via direct API calls and feeds.
- Politeness: arXiv requires pauses between API requests; OpenAlex and Semantic Scholar use API
  keys; enrichment backfills slowly within a daily budget.
- Open: exact feeds per signal source; how to resolve conference best-paper and test-of-time lists.

### 2. Merge duplicates (Settled approach, threshold open)
- Exact keys: arXiv ID, DOI, OpenAlex work ID. Preprint and journal versions merge into one item.
- Near-duplicates by embedding similarity; threshold tuned in S2.

### 3. Signal attachment (Settled)
- Commentary article → paper by extracting DOI / arXiv links from the article; LLM fallback when
  no link. Store signal type, source and strength per item.

### 4. Filters and triage (Settled)
- Free filters first: category scope, interfaces rule, blocklist of predatory journals and paper mills.
- Haiku triage on abstracts (Batch API). Output schema: idea clarity, surprise, consequence,
  substance vs incremental, junk flags, field and subfield. Prompt lives in `prompts/`.

### 5. Prior score (Settled approach, weights open)
- Combine triage scores with signals. **Every signal is capped** (citations, recency, expert
  coverage) so none dominates. Weights live in config, not code.

### 6. Text extraction (Open: S1)
- Order: arXiv HTML → LaTeX source → PDF parser. Journal papers: Unpaywall open-access copy if any;
  else abstract only (labelled, ranking penalty).
- Output: clean text with sections, equations as LaTeX, figure captions; key figure image when
  available from arXiv HTML. No PDF figure cropping in v1.

### 7. Classics job (Settled)
- Weekly. OpenAlex query for papers older than ~3 years with high recent citation velocity,
  especially those cited by current frontier items. Same triage.

### 8. Card generation (Settled)
- Slide 1 (hook) for the top ~100 by Sonnet from the abstract, nightly via Batch API.
- Full carousels for the top ~30 by Sonnet from extracted key sections (~8k tokens), nightly.
- Depth on demand: when the reader swipes sideways on an item without a full carousel, the API
  generates it synchronously with Sonnet (full price, small volume).
- Output: structured slides as JSON (schema in the implementation plan) with **a source-passage
  reference for every number and claim**, plus a why-picked tag. Character limits per slide sized
  so nothing scrolls on the phone.
- Prompt: `prompts/card_v4.txt` with the reader profile injected from
  `config/reader_profile.local.yaml`.

### 9. Faithfulness check (Settled)
- Haiku verifies each claim against its referenced passage. Fail → one rewrite → fail again → drop.
- Logged per card so prompt changes can be evaluated on pass rate.

### 10. Maths rendering (Open: S3)
- Equations rendered to SVG on the server during the batch; the app only displays images.

### 11. Embeddings (Open: S2)
- Local open-source model on the VPS CPU; vectors in pgvector. Used for merging, spacing related
  items, subfield features and related-item threads.

### 12. Ranking (Settled for M1–M3)
- M1: prior score + fixed field rotation. Nothing learned yet.
- M3: per-subfield affinity from gestures (slow decay, half-life ~1–2 months), rotation of field,
  type and source, ~20% exploration slots, empty-field fallback, spacing of related items,
  why-picked tag. No contextual bandit (see DECISIONS).

### 13. Storage (Settled)
- Postgres + pgvector. Core entities: paper, version, signal, triage result, extracted text ref,
  card, card slides, faithfulness result, feed item, gesture event, saved collection, ranker state,
  run log.
- Retention: unseen items expire after ~90 days; engaged items kept forever. Extracted text is
  cache, safe to drop and recompute.

### 14. API (Settled shape, framework open)
- Single-user bearer token. HTTPS only.
- Endpoints (indicative): get feed page (cursor), get card depth, post gesture events (batched),
  saved collections CRUD, explore fields and subtopics, run status.

### 15. Scheduler and runs (Settled)
- Nightly pipeline and weekly classics job on the VPS (cron or systemd timers). Batch submit,
  poll, and resume after interruption.
- **Run log and status:** each run records counts per stage, failures, tokens and cost. A status
  endpoint shows the last run in the app's settings, so a silent failure is visible.
- Cost guardrails: per-run token budget in config; monthly spend limit in the Anthropic console.

### 16. Android app (Settled)
- Kotlin + Compose. VerticalPager containing a HorizontalPager per item. Coil for images, Room for
  offline cache, WorkManager for prefetch, Retrofit or Ktor, share intent to Claude.
- Renders server-structured slides generically (no per-field layouts in the app).
- Gesture tuning: diagonal swipes, flings at carousel ends, pinch-zoom on figures. No slide
  scrolls internally.
- Distribution: signed APK on GitHub Releases, built by CI on version tags.

### 17. CI (Settled)
- GitHub Actions on every PR: backend lint + tests, Android build + unit tests.
- PRs that touch `prompts/` run the card eval and post a summary.
- Secrets only in GitHub Secrets.

---

## Risks and fallbacks

| Risk | Fallback |
|---|---|
| A source changes or blocks scripts | Per-source adapters; a failing source logs and is skipped, never fails the run |
| Rate limits | Daily budgets and slow backfill |
| Batch API delay | Feed serves yesterday's cards; nothing breaks if a night is late |
| Card hallucination | Faithfulness check; drop rather than ship |
| Thin fields | Classics/reviews fill the turn, else skip |
| Gesture conflicts in nested pagers | Tune early in M1 with real cards; no internal scrolling |
| Cost creep | Per-run budget, console spend cap, cost in run log |
