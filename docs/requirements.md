# Requirements

Source of truth for what frontier-feed is and why. Changes are logged in `DECISIONS.md`.
Last updated: 2026-12-06 (focus fields; see `DECISIONS.md`).

## 1. Goal and principles

A personal Android app that feeds a steady stream of vetted, genuinely interesting papers
through an Instagram-style swipe feed, in a few **focus fields** at a time, adding fields as the
reader's understanding grows. The aim is curiosity and learning: the feed surfaces papers worth
a deep dive, and the deep dives (in Claude) are where most learning happens. Not industry news,
not a career tool.

- **Interesting over important.** Items are ranked on how surprising, substantive and
  consequential they are (what becomes possible if the result holds; for maths, what it
  unlocks). Within the active fields, no paper is favoured for being "foundational" or useful;
  importance enters only through time-tested signals (the proven lane).
- **Focus, then widen.** A few fields are active at a time, with set shares (§2). The reader adds
  a field when they judge their understanding sufficient; the knowledge map (§5) shows where
  they stand. Paused fields aren't fetched.
- **Variety by design.** The feed rotates across fields, item types and sources.
- **No hype.** Discovery leans on expert curation and time-tested signals, not headlines.
  Curation nominates; it never approves.
- **Truth first.** Every sentence on a card traces to a passage in its input (the paper, expert
  commentary, or concept background). Cards that can't be verified don't ship. Debate and
  criticism are shown, not hidden.
- **Cards teach.** A card explains what was found, why it matters and why it works, at the
  reader's level, and gives the reader something to ask in the deep dive.
- **Only the healthy parts of Instagram.** Low-friction swiping, depth on demand, implicit
  feedback. No time-maximising metrics, no scores or streaks, no social features, no
  notifications, no feed narrowing.
- **Deep dives happen in Claude.** One tap hands a paper to the Claude app.
- **No rating chores.** The reader isn't asked to rate cards or papers, during development or in
  use, unless a specific decision truly can't be made without it. Quality is learned from normal
  reading.
- **Personal tool.** Single user, phone only, no accounts. Nothing personal in the public repo.
- **No hardcoding.** Numbers in this document (usually marked ~) are starting values kept in
  config, each with its reason and the signal that tunes it (table in `architecture-brief.md`,
  "Tunable values"). Design follows the goals, not the latest remark.

## 2. Scope

**Active fields** (shares are starting values in config; the reader changes them):

| Share | Field | Includes |
|---|---|---|
| ~⅓ of the main share | AI and machine learning | ML, LLMs and language, vision, learning theory, AI systems |
| ~⅓ of the main share | Robotics and self-driving | Robot learning, manipulation, locomotion, autonomous driving, embodied AI |
| ~⅓ of the main share | AI in pharma and health | Drug discovery, clinical and health data, medical AI: papers where AI or ML is the core contribution, applied to pharma or health |
| Small slot, starting ~15% of the feed | Space, astrophysics and cosmology; quantum | What's out there: black holes (incl. Hawking radiation and their thermodynamics), dark matter and dark energy, the universe's expansion (incl. the Hubble tension), the CMB and early universe, gravitational waves, galaxies and stars, exoplanets, planets and moons, discoveries from missions and telescopes; theory as well as observation; missions themselves when the mission is the story. Not spacecraft or instrument engineering, space plasma or heliophysics. Quantum computing and information |

**Paused fields** (in scope, not fetched until the reader adds them): the rest of the table below.

In scope overall: tech, physics and maths.

| Area | Includes |
|---|---|
| Computer science and AI | ML, theory of computation, systems, graphics, robotics, autonomous driving |
| Electrical engineering | Chips and semiconductors, telecom and signal processing |
| Physics | All branches incl. quantum, condensed matter, astrophysics, high-energy, energy physics |
| Maths | Pure and applied |
| Space and aerospace | Propulsion, spacecraft, instrumentation, planetary defence (paused; the active space group is astrophysics and cosmology, above) |
| Infrastructure and construction tech | Small bucket |

**Interfaces rule:** a biology or chemistry paper qualifies only when its core idea is
computational, physical or mathematical. **Pharma and health:** papers where AI or ML is the core
contribution, applied to drug discovery, clinical or health data, or medicine, are in (active
field). Plain biology or medicine without an AI focus stays out.

Out: chemistry, biology, medicine and economics beyond these rules; consulting reports; company
filings and earnings calls; patents; telecom standards.

## 3. Content

| Type | What | Qualifies when |
|---|---|---|
| Frontier, fresh | New papers (days old) | An independent expert pick, or a confident, consistent day-0 judgement (§8 step 6); junk filter and faithfulness check |
| Frontier, proven | Recent papers (weeks old) | On the watch list, their post-publication signals clear the bar (§8 step 7); junk filter and faithfulness check |
| Classic | Older landmark papers | Still relevant now: high recent citation velocity, cited by current frontier work, or test-of-time awards |
| Review | Survey articles | Same quality bar |

- **Importance is not judged on day 0 alone.** Neither experts nor models can reliably tell how
  important a brand-new paper is (`docs/research/selection-quality.md`). Fresh papers enter only
  on strong day-0 evidence; most frontier papers enter once time has shown they matter.
- Recency is not a filter, but classics are a small share: they start at about 1 in 15 items,
  and only when they are surprising and still relevant; the ranker adjusts from reading.
- Classics in the reader's strong areas are down-weighted at cold start until "already know
  this" feedback takes over.
- **Junk, filtered:** incremental-only results, salami-sliced papers, paper mills and predatory
  journals, AI-generated filler, press claims without a paper, retracted papers.
- **Criticism is classified, not ignored:**
  | Kind | Action |
  |---|---|
  | Scope or assumption caveats | Shown on the card |
  | Live scientific debate | Labelled **contested**; both sides shown |
  | Validity challenged (failed replications, serious flaws) | Excluded, or shown as **disputed** with a ranking penalty |
  | Retracted | Excluded, including items already shown |
- **Paywalled papers** are allowed: card built from abstract plus expert commentary, labelled
  "abstract only", with a ranking penalty.

## 4. Sources

Two candidate lanes. Every item, from either lane, passes the same checks.

**Curated lane** (most of the feed), by signal tier:
1. **Expert commentary:** Quanta; APS *Physics* (Viewpoints, Synopses); Nature News & Views and
   Research Highlights; AAS Nova; IEEE Spectrum (chips, robotics, space, energy).
2. **Editor picks:** Physical Review Editors' Suggestions (chosen to promote reading across fields).
3. **Awards:** best-paper and test-of-time awards (STOC/FOCS, NeurIPS/ICML, CVPR, SIGGRAPH,
   RSS/CoRL, ISSCC/Hot Chips); test-of-time awards also feed classics.
4. **Expert blogs:** e.g. Tao, Aaronson, Kalai, Computational Complexity.
5. **Community:** HF Daily Papers, alphaXiv, Hacker News. Capped; **cannot nominate alone**
   (needs a second, independent signal or a short wait).
- **Excluded as nominators:** university press releases and press aggregators (phys.org,
  ScienceDaily, EurekAlert), New Scientist.
- Ten outlets covering one announcement count as one signal.

**Firehose lane:** arXiv (physics, maths, CS, EE) and journals via OpenAlex and Crossref. Triage
here is mainly a **junk filter**; survivors go on the watch list (§8) and become proven picks if
their signals mature, or fresh picks only if the day-0 judge is confident.
Its share follows curation density (larger for thin fields such as chips, space and robotics),
starting near 25% of slots and tuned from usage.
**Journals are narrowed by measurement** (S4, #34): only OpenAlex subfields whose measured qualify
rate justifies the cost, plus the subfields thin rotation groups need for coverage (e.g. chips,
space) even at low rates. The list is config, re-measured monthly from collected data; a per-venue
list follows once several weeks of data exist.

**Enrichment:** Semantic Scholar (influential citations, related papers, citation contexts,
embeddings); OpenAlex (topics, metadata); Unpaywall (open-access full text); Crossref
(retractions, including Retraction Watch data).

All sources are accessed by direct API calls or feeds. Rate limits are budgeted (API keys from
day one; slow backfill rather than bursts).

## 5. Surfaces and card format

- **Feed:** full screen, one item at a time. Swipe up for the next item, sideways for depth.
  **The feed only shows items whose full carousel is ready.**
- **Carousel per item (five slides):**
  1. Hook: key figure (or typeset key statement), headline stating the result in words the
     reader can follow before reading the card, one-line consequence, tags (field, year, evidence
     level incl. contested/disputed, type) and a short why-picked tag that says whether the item
     is **fresh** or **proven**, and why (e.g. "Editors' Suggestion", "cited by 12 papers in 6 weeks"). The evidence level is set
     in code from metadata, never written by the model.
  2. The idea: the claim, the problem, and why it was hard.
  3. How it works: the key move and why it works.
  4. What it shows, and its limits: the numbers that carry the result (only ones the reader can
     interpret), plus caveats and critics' views where they exist.
  5. Where it leads: connections, open questions, paper link, share to Claude, save.
- **Concepts:** each card explains the concepts outside the reader's knowledge that the result
  needs (usually 2–3, limited by what one screen per slide can teach), using supplied background
  text. Each concept has a live status (see §7, reader model): *new* →
  explained in full; *learning* → a one-clause reminder; *familiar* → not explained.
- **Sources visible:** the reader can tap a sentence to see the passage it rests on.
- **Slides never scroll internally.** Card text limits are sized to the phone screen.
- **Cards arrive as structured slides**; the app renders whatever it receives, so card content
  changes never need an app update.
- **Explore:** grid of fields and subtopics, each opens a feed limited to it.
- **Saved:** collections.
- **Knowledge map:** per field, concepts met and familiar, grouped by the level they're usually
  taught at (high school, undergraduate, graduate, research frontier), and research topics met.
  Labelled as exposure ("met", "familiar"), never mastery. A map to look at, never a score: no
  badges, streaks, targets or notifications.
- **Daily marker:** soft divider after today's best frontier items (fresh and proven); the feed continues with
  classics, reviews and exploration.
- **No backlog:** unsaved items expire quietly; the feed is ranked best-first.
- **End of feed:** when the prepared cards run out, a quiet "that's everything for today" line.
  Reaching it often is the signal that the budget limits reading (§10).
- **No notifications.** Budget notices appear as a quiet line in the feed and in the status screen.
- Visual direction: `design.md`.

## 6. Gestures and feedback

| Gesture | Meaning | Signal |
|---|---|---|
| Share to Claude | Wanted to go deeper | Strongest positive |
| Double-tap | Fascinating | Strong positive |
| Save | Keep it | Strong positive |
| Open the paper | Wanted the source | Strong positive |
| Reach the last slide | Fully engaged | Strong positive; also a card-quality signal |
| Swipe sideways | Interested | Positive |
| Drop off mid-carousel | Card lost the reader | Card-quality signal |
| Swipe up within ~2 s | Not interesting | Negative (topic) |
| Long-press | Not interesting / junk / already know this / explain this again | Explicit, optional |

- Swipe-aways from the hook mostly inform the ranker about topics; behaviour inside an entered
  carousel measures card quality.
- Dwell time is never a quality or ranking target.
- **The reader is never asked to rate papers.** Long-press options are optional.

## 7. Ranking

Runs on the phone.
- **Per-subfield affinity** from gestures, combined with each item's prior score; a readable
  interest profile is maintained by the nightly job from synced gestures and informs which cards
  get written.
- **Coverage is fixed, not learned:** the active fields rotate by their shares (§2); the ranker
  only chooses within a field's turn. Item type and source also rotate.
- **Rotation groups come from the taxonomy,** not a hand-written list: groups of OpenAlex
  subfields and arXiv categories (config), covering everything in scope, with no catch-all
  "Other" for in-scope work. A paper's group comes from its metadata, never from a model.
- **Exploration slots:** about 20% of items chosen outside current affinities, inside the active
  fields (subfields the reader has barely met). Paused fields never appear.
- **Capped signals:** citations, recency and expert signals each have a ceiling.
- **Fresh and proven:** no fixed split. Each item qualifies by its own bar; the ranker tunes the
  mix from usage.
- **Slow interest decay:** half-life of roughly 1–2 months.
- **Empty field:** its turn goes to that field's classics or reviews; else skipped. The quality
  bar is never lowered to fill a slot.
- **Spacing:** near-duplicates and closely related items are kept apart.
- **Why-picked tag** on every card.
- **Cold start:** prior score only, until enough gestures accumulate.

**Reader model** (the profile that grows with the reader):
- **Baseline:** the static reader profile (`config/reader_profile.local.yaml`), kept as is.
- **Live concept state** per concept: *new* → *learning* → *familiar*.
  - An explanation counts only when the reader actually reached the slide that explains it.
  - About 3 full explanations move a concept to *learning*; about 3 reminders move it to *familiar*.
  - A concept unseen for ~2–3 months drops back one step.
  - These counts are starting values, tuned per field by how often the reader uses "explain this
    again" (more repetition needed) and "already know this" (less).
  - Long-press "explain this again" resets it to *new*. "Already know this" marks the card's
    concepts *familiar*.
- **Per card:** the writer receives the status of each concept it plans to use (full / reminder / skip).
- **Per field:** a nightly summary of the concept state (e.g. "familiar with …; learning …; met … once")
  is added to the profile, so the writer calibrates even for concepts the reader hasn't met.
- Starts empty: outside the reader's strong areas, everything is explained in full at first.

## 8. Pipeline

Nightly batch job (Batch API), run from a private repository so its logs stay private:
1. Pull candidates from both lanes and the signal sources; check retractions.
2. Merge duplicates (DOI, arXiv ID, OpenAlex ID; embeddings for near-duplicates from M3).
3. Attach signals (commentary → paper via links, LLM fallback); classify criticism.
4. Free filters: scope, interfaces rule, junk sources.
5. **Junk filter:** Haiku triage on abstracts, with a short prompt (no related papers: S4, #33). Drops the
   clearly trivial, untestable, off-scope or abstract-less, and flags hype. Field comes from
   metadata (arXiv category, OpenAlex topic), not from the model.
6. **Day-0 judge (fresh picks):** on a short-list per field, with authors and affiliations hidden,
   several judgements averaged and papers compared within their field. Only items that clear a
   high bar, or carry an independent expert pick, become fresh picks.
7. **Watch list (proven picks):** every survivor is kept for a per-field window. Its signals are
   refreshed from free metadata: citations from other papers, influential citations, expert
   commentary, code reuse, critics' responses, journal acceptance. It becomes a proven pick as soon
   as its signals clear the bar; otherwise it expires quietly at the end of the window. Window
   lengths and bars are tunable values, set from measurements (S5).
8. Prior score from fresh or proven evidence and capped signals.
9. Text extraction (settled by S1): arXiv HTML first, then LaTeX source. Journal papers not on
   arXiv: the publisher's structured full text (JATS XML via Unpaywall or Europe PMC) first, then
   pypdf. Key sections **including results**; if the results can't be found, the card is
   "abstract only" (labelled, ranking penalty).
10. **Context gathering:** expert commentary when it exists; concept background for the key
   concepts the card needs (Haiku picks the concepts; short encyclopedia-style texts, cached per
   concept).
11. **Cards:** Sonnet writes full carousels, output in labelled lines with the Citations API.
   How many: at cold start, as many as the paced budget allows; once there is usage, the items
   the reader reached per day recently times a margin (starting 1.5×), capped by the pacing.
   Budget not needed is not spent. The evidence level is set in code from metadata (arXiv,
   OpenAlex, Crossref), not written by the model.
12. **Faithfulness check:** Haiku checks each sentence against its own cited passage. An uncited
    sentence is first checked against the citations of its slide; if they support it, it takes
    them. Otherwise it is deleted. Then the quality gate (§12) runs. A failing card gets one
    rewrite, then is dropped.
    **Claims vs evidence:** with the full text in hand, the gate also checks the paper's headline
    claims against its own results. An overclaimed paper is downgraded (the card says so) or dropped.
13. Weekly classics job: older papers still heavily cited, especially by current frontier work.
14. Profile update from synced gestures; run log with counts, failures, tokens and cost.

**No LLM calls at runtime.** The phone holds no API key. If usage later shows the reader often
runs out of prepared cards, an on-demand fallback through a small key-holding proxy can be added.

On the phone: cards prefetched; gestures, ranking, concept tracking and the knowledge map run
locally; gestures sync to private storage for the nightly job.

Figures: from arXiv HTML. Papers without HTML show the typeset key statement instead.

**Retention:** unseen items expire after about 90 days; anything the reader engaged with is kept.

## 9. Tech stack

- Android: Kotlin, Jetpack Compose (VerticalPager with a HorizontalPager per item), Coil, Room,
  WorkManager, share intent to Claude. Installed as an APK from GitHub Releases.
- Backend: Python nightly job on GitHub Actions in a private repository (code from this public
  repo); private object storage for cards and synced gestures. A small VPS only if a later need
  requires a live endpoint.
- Models: Claude Haiku 5.5 (triage, concept picking, faithfulness), Claude Sonnet 5.5 (cards,
  effort `medium`), Claude Opus 5.5 (evaluation judge; per card only for the two-line hook check). The quality-gate
  model is the cheapest one that agrees well enough with the Opus judge (chosen in V7). Embeddings from Semantic Scholar where
  available.
- Maths rendering: on the phone natively or on the server (decided by spike).
- Single-user access to private storage; monthly spend limit in the Anthropic console.

## 10. Budget

**Hard cap: $25/month**, never exceeded:
- The nightly job paces spending against the **monthly** cap, not a fixed daily amount:
  (cap − spent) ÷ days left, fixed costs (triage, checks) first. Budget a light day doesn't use stays
  available, so after a heavy reading day the next night writes more. One night can spend at most a
  multiple of the even daily share (config, starting 3×), so one binge can't empty the month.
- Cards not read on a light day stay in the feed until they expire, so a heavy day keeps going
  into them, best first.
- The Anthropic console spend limit is set to the same amount as a backstop.
- When the cap limits cards, the feed continues with already-written items, and the reader is told
  through a quiet feed line and the status screen, plus a `needs-decision` issue. The owner decides
  whether to raise the cap.

How many cards the cap pays for is measured, not assumed:
- **Measured (T2, batch):** a Sonnet card with citations costs ~$0.023 at first attempt and
  ~$0.045 including rewrites at T2's rewrite rate.
- **Triage (measured, S4):** $0.000165 per paper. Estimate after narrowing journals and shortening
  the junk-filter prompt: ~$5–7/month. Watch-list refreshes use free metadata.
- **Measured (V7 held-out, #24):** 16 of 20 cards kept; $0.071 per kept card with checks at list
  price, which is ≈ 8.4–9.4 cards/day at $25. With checks on the Batch API (estimated): $0.059,
  ≈ 10–11 cards/day.
- The reader's real demand is learned from usage (items reached per day, end-of-feed hits).

## 11. Card prompt

Locked version: **`prompts/card_v7.txt` (locked 2026-12-06, #24, #45)**; it replaces v4 when
V7's PR merges. v5/v6 were explored and not adopted (see `DECISIONS.md`). **The card approach is locked (2026-12-04):** v7 = v5's
principles (without the evidence-level sentence, now set in code) + expert commentary + concept
background + live concept state + Citations with the per-sentence check + the jargon gate. No further prompt experiments before M1. v7 gets one
confirmation run on the dev set and one lock decision on the held-out set; after that, real usage
drives changes (live comparisons, §12). **Limits:** each card carries the limitations the paper
itself states, cited, plus a note when its claims outrun its evidence; this is ensured by the
claims-vs-evidence check (#38), not by uncited statements. Principles: truth first (every sentence traces to the input); inform, don't sell;
explain why, not only what; mechanism, not apparatus; explain with the field's real concepts,
using the supplied background; only the concepts the result needs (usually 2–3); numbers only when they carry the result
and the reader can interpret them; limits and debate are part of the result; rules state their
reasons. Reader profile is injected from `config/reader_profile.local.yaml` (never committed).

## 12. Evaluation

- **Judge:** Opus with yes/no criteria (gets what was found and why; hook readable before the card;
  jargon introduced only when needed and explained; no selling, limits stated). Pairwise
  comparisons run in both orders and count only if consistent. Runs in evaluation only.
- **No owner-label calibration.** The judge is used as is, for technical checks and regressions;
  it isn't calibrated against owner ratings. Card quality is judged in use (see Live).
- **Paper sets:** dev (~20, used for iteration), held-out (~20, only for lock
  decisions), retired (overused or already read). Across all fields, weighted to far fields,
  mixed types, with and without coverage.
- **Live (the main measure of card quality):** how far the reader gets through each card, where
  they drop off, "explain this again", and quick swipe-aways. Prompt versions are compared by
  randomising per paper and measuring completion and drop-off inside entered carousels (a few
  weeks per comparison).
- **Quality gate in the pipeline:** runs on every card, using the cheapest model that agrees well
  enough with the Opus judge (chosen in V7, provisional), except the hook: **Opus checks the hook
  (headline and line) only**, which costs about $0.003 a card, because the cheaper models agreed with
  Opus on hooks only about half the time. It hard-fails only on what blocks understanding: (a) the
  hook isn't readable before the card, including any undefined term or notation in the headline or
  line; (b) the card doesn't convey what was found and why it matters; (c) a slide that wouldn't fit
  one screen. Word caps allow a tolerance (config, starting +15%); a slide beyond it is trimmed
  (citations kept, the changed sentences re-checked) rather than dropped. The caps are tuned in M1
  from how slides actually fit on the phone. Other undefined terms become rewrite hints: the rewrite **replaces
  unneeded terms with plain words** and explains only the concepts the result needs. A failing card
  gets one rewrite, then is dropped. Terms per card are logged as a metric.
- Prompt optimisation tools (e.g. DSPy GEPA) may be used after M1, against live signals.
- **Selection quality** is measured without relying on the reader's expertise: a backtest against
  later outcomes (field-normalised citations, expert commentary, top-venue acceptance), and
  agreement with independent expert picks with the curated label hidden. The reader judges
  interest; the pipeline is held to account for quality.

## 13. Out of scope

iOS, web or laptop versions; in-app explainer; notifications; social features; news tracking
and hype tracing; prerequisite ladders; asking the reader to rate papers once the app is live;
scores, badges or streaks; LLM calls at runtime (until usage shows the need).
