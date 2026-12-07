# Architecture brief

Written by the product channel for Claude Code. For each component: what is settled, what is
open, the options worth testing, and how to choose. Claude Code runs the spikes and tests, makes
the code-level choices, and writes `docs/implementation-plan.md`, which the product channel
reviews against `requirements.md` before M1 starts. Options per component are surveyed in
`docs/research/components.md`; the whole-flow reasoning is in `docs/research/architecture.md`.

Status key: **Settled** = decided, build it. **Open** = choose via the named spike/test or in the
implementation plan.

---

## Spikes and tests

Before M1: **V7** and **S4**, then the implementation plan. S2 moved to M3 and S3 to M4
(alignment review, 2026-12-05). **S5** runs alongside M1 and doesn't block it: M1 starts with
expert (fresh) picks and the junk filter, and the watch list collects from day one; proven picks
switch on once S5 has set the windows and bars.

| ID | Question | Method | Choose by |
|---|---|---|---|
| S1 | Which text-extraction path gives the card writer the best input? | arXiv HTML, LaTeX source and 2–3 PDF parsers on ~20 papers across fields, incl. maths-heavy, journal PDFs and Nature-style papers without headings | Sections found (intro, **results**, conclusion), equations as LaTeX, captions kept, CPU time, licence |
| S2 (M3) | Embeddings | Semantic Scholar's precomputed embeddings vs a local model (e.g. SPECTER2), on near-duplicates and related-paper retrieval | Accuracy, coverage of new papers, cost |
| S3 (M4) | Maths rendering | Native on the phone (e.g. RaTeX, KaTeX-compatible) vs server-side SVG, on real paper equations | Correctness, speed, APK size |
| T1 | Does concept background make far-field cards understood? | Done (#18): 3 yes, 3 partly (concepts never met: acceptable), 2 no (jargon) | Adopted, with the jargon gate and live concept state |
| T2 | Citations line-format output | Done (#19): labelled lines parsed 10/10; 93% of factual sentences cited (~98% without the evidence-level sentence); 96% of cited sentences supported | Adopted, with the evidence level set in code and the uncited-sentence rule (component 10) |
| V7 | Confirm and lock the card approach (technical check, no owner ratings) | v7 assembled from the locked approach; one dev-set run (parse, citations, checks, gate, judge), one held-out run, then lock. Also picks the gate model: Haiku and Sonnet checked against the Opus judge (provisional) | Parse and citation rates, gate pass rate, cost per card, no regressions vs T1 |
| S5 | When does a paper's importance become visible? | Signal build-up over time per field on past months; backtest of the watch list against later outcomes; blind agreement of the day-0 judge with expert picks; judge setups (blinding, averaging, within-field comparison) compared | Window and bars per field, judge setup, enrichment of picks for papers that later mattered |
| S4 | Does selection pick good papers? | One recent week through ingestion, free filters, Haiku triage and prior score; owner marks ~40 items (top 30 + 10 random rejects) interesting / meh / hype-or-junk, scores hidden | Share of interesting top picks, no hype at the top, rejects rightly rejected, per-field supply, daily volumes |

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
- Near-duplicates by embedding similarity (S2, M3). M1 merges on exact keys only.

### 3. Signals and criticism (Settled)
- Commentary article → paper via its links; LLM fallback. Store signal type, tier, source.
- Community-only items need a second independent signal or a short wait.
- Criticism classified as caveat / contested / disputed / retracted from commentary and citation
  contexts (Semantic Scholar); actions per `requirements.md` §3.

### 4. Filters, triage and the day-0 judge (Settled roles; setup open: S5)
- Free filters first: scope, interfaces rule, blocklists, retractions.
- Haiku triage (Batch API) as a **junk filter**: trivial, untestable, off-scope, abstract-less,
  hype flag. No related papers (S4, #33); short prompt. Field and subfield from metadata.
- **Day-0 judge** for fresh picks, on a per-field short-list only: authors and affiliations
  hidden; k judgements averaged; within-field pairwise comparison. High bar. Expert picks
  (curated tiers 1–4) qualify as fresh without it.

### 4b. Watch list (Settled design; window and bars open: S5)
- Every junk-filter survivor is stored with its signals (small records, private storage).
- Nightly refresh from free metadata (Semantic Scholar, OpenAlex, Crossref, curated feeds,
  critics): citations from other papers and influential citations, expert commentary, code
  reuse, journal acceptance, criticism.
- Becomes a **proven pick** as soon as its signals clear the field's bar; expires at the end of
  the field's window. Hype-resistant signals weigh more than community upvotes.

### 5. Prior score (Settled approach, weights open)
- Triage scores combined with capped signals; weights in config, not code.

### 6. Text extraction (Settled: S1, #2)
- Order: arXiv HTML (own LaTeXML parser) → arXiv LaTeX source → journal structured full text
  (JATS XML via Unpaywall / Europe PMC; open for M1) → pypdf → abstract only. No ML PDF parser
  in the nightly job. Results section not found → "abstract only" card.
- Output: key sections incl. results, equations as LaTeX, captions; key figure from arXiv HTML.

### 7. Classics job (Settled)
- Weekly; OpenAlex/Semantic Scholar for older papers with high recent citation velocity or cited
  by current frontier items; test-of-time awards.

### 8. Context gathering (Settled design, test T1)
- Expert commentary text when the item has it.
- Concept background: Haiku names the concepts outside the reader profile that the result
  needs (usually 2–3); fetch a short encyclopedia-style text per concept (start with Wikipedia
  lead sections; parent concept as fallback; Haiku confirms the match); cache per concept.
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
- **Evidence level** set in code from metadata (arXiv, OpenAlex, Crossref) and shown as a tag;
  the model doesn't write it.
- **How many cards:** cold start = what the paced budget allows; afterwards items reached per
  day recently × margin (config, starting 1.5×), capped by pacing.
- **Quality gate:** after the faithfulness check, by the gate model (the cheapest that agrees with
  the Opus judge, chosen in V7); the hook (two lines) is checked by Opus. Hard-fails: hook
  unreadable (incl. any undefined term in headline or line), what-and-why not conveyed, a slide that
  wouldn't fit one screen. Word caps have a tolerance (config); beyond it the slide is trimmed with
  citations kept and re-checked, not dropped. Other terms → rewrite hints
  (replace with plain words, don't explain). Fail → one rewrite → fail again → drop.
- **Claims vs evidence:** the gate also compares the paper's headline claims with its own results
  (full text); overclaimed → downgraded with a note on the card, or dropped.

### 10. Faithfulness check (Settled, T2 done)
- Haiku checks each sentence against its own cited passages (supported / partial / not supported).
- Uncited sentence → checked against its slide's citations; supported → takes them; else deleted.
- Then the quality gate (component 9). Fail → one rewrite → fail again → drop. Logged per card,
  with counts of each step so the rule can be judged.
- Checker items missing from the answer are retried, not counted as failures.

### 11. Maths rendering (Open: S3, M4). In M1, notation shows as plain LaTeX.

### 12. Embeddings (Open: S2, M3)

### 13. Ranking and learning state (Settled; on the phone)
- M1: prior score + rotation over taxonomy-derived groups (config).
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
- Budget pacing toward the $25/month hard cap: monthly, not daily, so unused budget carries over
  within the month; a per-night ceiling (multiple of the even share, config); console limit as backstop; cap events produce a
  feed notice and a `needs-decision` issue.
- Run log: counts per stage, failures, tokens, cost, nominating signal per shipped item.

### 16. Evaluation (Settled)
- Eval harness: dev / held-out / retired paper sets; Opus judge with yes/no criteria and both-order
  pairwise; no owner-label calibration; limit checks.
- Live A/B: per-paper randomised prompt versions; completion and drop-off metrics.
- Selection: backtest against later outcomes; blind agreement with expert picks (S5).

### 17. Android app (Settled)
- Kotlin + Compose; VerticalPager with a HorizontalPager per item; Coil, Room, WorkManager, share
  intent to Claude. Renders server-structured slides generically. Tap a sentence to see its source.
- No slide scrolls internally. Distribution: signed APK on GitHub Releases, built by CI.

### 18. CI (Settled)
- GitHub Actions on every PR: backend tests and the hard-rules check (built, #29); Android build +
  unit tests from M1b.
- PRs touching `prompts/` carry an eval summary in their description (card prompts: the card eval
  on the dev set; other prompts: the eval named in their issue), enforced by the hard-rules check
  (#29). The eval is not run in CI: no API key goes into public-repo CI and no spend per PR
  (decided on #5: https://github.com/pradyten/frontier-feed/issues/5#issuecomment-7473226608).
- Secrets only in GitHub Secrets (and the private job repo).

---

## Tunable values

Starting values, kept in config (not code), each with its reason and what tunes it.

| Value | Start | Reason | Tuned by |
|---|---|---|---|
| Full explanations before *learning* | ~3 | Repetition makes concepts stick | "Explain this again" / "already know this" rates, per field |
| Reminders before *familiar* | ~3 | Same | Same |
| Unseen gap before a concept drops back | ~2–3 months | Forgetting | Same |
| Concepts per card | needs of the result, usually 2–3 | One screen per slide | Jargon gate failures, drop-off on concept slides |
| Exploration share | ~20%, inside active fields | Variety; barely-met subfields | Usage (M3) |
| Firehose share | ~25% | Thin curated fields | S4 volumes, then usage |
| Classics and reviews | ~1 in 15 | Surprising, still-relevant older work only; reader rarely dives into classics | Usage (M3) |
| Field shares | AI/ML, robotics and self-driving, AI in pharma and health equal; space, aerospace and quantum ~15% together | Focus fields (DECISIONS 2026-12-06) | The reader, as fields are added or rebalanced |
| Interest half-life | 1–2 months | Interests drift slowly | Usage (M3) |
| Quick swipe-away | ~2 s | Glance vs read | Gesture tuning (M4) |
| Unseen item expiry | ~90 days | No backlog | Design choice |
| Card margin over recent reading | 1.5× | Don't run out daily | End-of-feed hits |
| Word-cap tolerance | +15% | A few words rarely changes whether a slide fits | On-phone fit measured in M1 |
| Per-night spend ceiling | 3× the even daily share | Heavy days allowed; the month can't be emptied in one night | End-of-month shortfalls |
| Journal subfields kept | S4's measured rates (#34) | Most journal volume is out-of-scope noise | Monthly re-measurement; per-venue list later |
| Watch-list window, per field | set by S5 | Fields mature at different speeds | Signal build-up measurements, refreshed periodically |
| Proven bar, per field | set by S5 | Enough independent evidence | Backtest against later outcomes |
| Day-0 judge: repeats averaged (k), short-list size | set by S5 | Single judgements are noisy | Agreement with expert picks vs cost |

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
