# Architecture brief

Written by the product channel for Claude Code. For each component: what is settled, what is
open, the options worth testing, and how to choose. Claude Code runs the spikes and tests, makes
the code-level choices, and writes `docs/implementation-plan.md`, which the product channel
reviews against `requirements.md` before M1 starts. Options per component are surveyed in
`docs/research/components.md`; the whole-flow reasoning is in `docs/research/architecture.md`.

Status key: **Settled** = decided, build it. **Open** = choose via the named spike/test or in the
implementation plan.

---

## Spikes and tests (before the implementation plan)

| ID | Question | Method | Choose by |
|---|---|---|---|
| S1 | Which text-extraction path gives the card writer the best input? | arXiv HTML, LaTeX source and 2–3 PDF parsers on ~20 papers across fields, incl. maths-heavy, journal PDFs and Nature-style papers without headings | Sections found (intro, **results**, conclusion), equations as LaTeX, captions kept, CPU time, licence |
| S2 | Embeddings | Semantic Scholar's precomputed embeddings vs a local model (e.g. SPECTER2), on near-duplicates and related-paper retrieval | Accuracy, coverage of new papers, cost |
| S3 | Maths rendering | Native on the phone (e.g. RaTeX, KaTeX-compatible) vs server-side SVG, on real paper equations | Correctness, speed, APK size |
| T1 | Does concept background make far-field cards understood? | Done (#18): 3 yes, 3 partly (concepts never met: acceptable), 2 no (jargon) | Adopted, with the jargon gate and live concept state |
| V7 | Confirm and lock the card approach | v7 assembled from the locked approach; one dev-set run (judge + owner skim), one held-out lock decision | Judge gate pass rate, owner labels, no regressions vs T1 |
| T2 | Citations line-format output | Prototype card writing with Citations API on the dev set | Every slide parsed; ≥ 95% of factual sentences cited; span-check pass rate |

Licences: AGPL/GPL tools may run on the server but must not be vendored into this MIT repo.
PaperScroll does arXiv HTML figure extraction and OpenAlex enrichment. Only versions ≤ 0.5.2 are MIT; from 0.6.0 it is PolyForm Strict (read-only). Build on ≤ 0.5.2 at most.

---

## Components

### 1. Ingestion (Settled, details open)
- Two lanes and the signal tiers in `requirements.md` §4, via direct API calls and feeds (RSS
  where available: APS Editors' Suggestions, APS *Physics*, Quanta, AAS Nova, IEEE Spectrum, Nature).
- Retraction check via Crossref (includes Retraction Watch data).
- Politeness: arXiv pauses; OpenAlex and Semantic Scholar keys; daily request budgets.
- Open: exact feed URLs; resolving award lists; firehose share per field (starts ~25% overall).

### 2. Merge duplicates (Settled approach, threshold open)
- Exact keys: arXiv ID, DOI, OpenAlex work ID. Preprint and journal versions merge.
- Near-duplicates by embedding similarity (S2).

### 3. Signals and criticism (Settled)
- Commentary article → paper via its links; LLM fallback. Store signal type, tier, source.
- Community-only items need a second independent signal or a short wait.
- Criticism classified as caveat / contested / disputed / retracted from commentary and citation
  contexts (Semantic Scholar); actions per `requirements.md` §3.

### 4. Filters and triage (Settled)
- Free filters first: scope, interfaces rule, blocklists, retractions.
- Haiku triage on abstracts **plus related papers** (Batch API): idea clarity, surprise,
  consequence, substance vs incremental, hype and junk flags, field and subfield.

### 5. Prior score (Settled approach, weights open)
- Triage scores combined with capped signals; weights in config, not code.

### 6. Text extraction (Open: S1)
- arXiv HTML → LaTeX source → PDF parser; journal papers via Unpaywall, else abstract only.
- Output: key sections incl. results, equations as LaTeX, captions; key figure from arXiv HTML.

### 7. Classics job (Settled)
- Weekly; OpenAlex/Semantic Scholar for older papers with high recent citation velocity or cited
  by current frontier items; test-of-time awards.

### 8. Context gathering (Settled design, test T1)
- Expert commentary text when the item has it.
- Concept background: Haiku names the 2–3 concepts outside the reader profile; fetch a short
  encyclopedia-style text per concept (start with Wikipedia lead sections; parent concept as
  fallback; Haiku confirms the match); cache per concept.
- Concept state from the phone (full / reminder / skip per concept) tells the writer how much to
  explain; a nightly per-field summary of the concept state goes into the profile
  (`requirements.md` §7, reader model).
- The card marks which slide explains which concept, so the phone can count an explanation only
  when the reader reached that slide.

### 9. Card generation (Settled; prompt v7 open)
- Sonnet 5.5, effort `medium`, Batch API, nightly. Number of cards = f(recent reading, budget).
- Input as separate documents with Citations enabled: paper sections, commentary, background.
- Output in labelled lines (slide fields), parsed into structured slides; every sentence carries
  citations, whose document index says paper / commentary / background.
- Each card records its concept IDs and OpenAlex topics.
- **Quality gate:** after the faithfulness check, the judge's hook and jargon checks; fail → one
  rewrite → fail again → drop.

### 10. Faithfulness check (Settled, test T2)
- Haiku checks each sentence against its own cited passage; uncited factual sentences flagged.
  Fail → one rewrite → fail again → drop. Logged per card.

### 11. Maths rendering (Open: S3)

### 12. Embeddings (Open: S2)

### 13. Ranking and learning state (Settled; on the phone)
- M1: prior score + fixed field rotation.
- M3: per-subfield affinity (half-life ~1–2 months), rotation of field/type/source, ~20%
  exploration (slight lean to barely-met fields), empty-field fallback, spacing, why-picked tag.
- Concept tracker (status new/learning/familiar, explanations reached, last seen, resets) and knowledge map (concept teaching levels from a
  cached Haiku tag; reference lists per field and level, approximate) on the phone. M2–M3.

### 14. Storage and sync (Settled shape)
- Private object storage: nightly card bundles; synced gesture log and concept state.
- Phone: Room cache of cards, gestures, concept state. No database server unless a later need appears.
- Retention: unseen items expire after ~90 days; engaged items kept forever.

### 15. Nightly job, budget and run log (Settled)
- GitHub Actions in a **private** repository that checks out this public code. Batch submit, poll,
  resume. Never print card text, gestures or the profile to logs.
- Budget pacing toward the $25/month hard cap; console limit as backstop; cap events produce a
  feed notice and a `needs-decision` issue.
- Run log: counts per stage, failures, tokens, cost, nominating signal per shipped item.

### 16. Evaluation (Settled)
- Eval harness: dev / held-out / retired paper sets; Opus judge with yes/no criteria and both-order
  pairwise; calibration against owner single-card labels; limit checks.
- Live A/B: per-paper randomised prompt versions; completion and drop-off metrics.

### 17. Android app (Settled)
- Kotlin + Compose; VerticalPager with a HorizontalPager per item; Coil, Room, WorkManager, share
  intent to Claude. Renders server-structured slides generically. Tap a sentence to see its source.
- No slide scrolls internally. Distribution: signed APK on GitHub Releases, built by CI.

### 18. CI (Settled)
- GitHub Actions on every PR: backend lint + tests, Android build + unit tests.
- PRs touching `prompts/` run the eval on the dev set and post the judge summary.
- Secrets only in GitHub Secrets (and the private job repo).

---

## Risks and fallbacks

| Risk | Fallback |
|---|---|
| A source changes or blocks scripts | Per-source adapters; failures logged and skipped, never fail the run |
| Rate limits | Daily budgets and slow backfill |
| Batch API delay | Feed serves already-written cards; nothing breaks if a night is late |
| Card hallucination | Citations + span check; drop rather than ship |
| Citations line parsing fragile | Fall back to JSON card + a second citation pass |
| Concept background off-target | Haiku match check; parent concept; skip background for that concept |
| Thin fields | Classics/reviews fill the turn, else skip; larger firehose share |
| Budget pressure | Pacing; cards capped; owner decides on raising the cap |
| Public logs leak personal data | Job runs in a private repo; no personal data printed |
