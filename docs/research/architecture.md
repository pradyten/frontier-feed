# Research: whole-flow architecture

Written by the product channel, 2026-12-03. Companion to `components.md`: instead of options per
component, this looks at which components should exist at all and how they fit together. The
chosen direction is recorded in `DECISIONS.md` (2026-12-03, "Design review outcome"), which refines
shape D below: no LLM calls at runtime, and the nightly job runs from a private repository.

---

## The seven architectural choices

1. **Where candidates come from.** Firehose + triage (catches unknown work, triage is the costly
   and weak step) / curation-first (start from what experts already picked; Paper Espresso covers
   only the ~2–3% curated by HF Daily Papers) / **two lanes** (curated lane for most of the feed,
   smaller firehose lane for hidden work).
2. **Fixed pipeline vs editor agent.** A pipeline is cheap and predictable; an agent researches
   each candidate (follows links, finds commentary and related work) before writing. Middle
   ground: a pipeline with one **context-gathering** step. The pilot cards the owner preferred were
   written after exactly this kind of research.
3. **When cards are made.** Nightly batch of a fixed number (Batch API discount; wastes or runs
   short as reading volume varies) / just in time (pay only for what's read; the reader can wait
   while a card is written) / **adaptive nightly batch** sized from recent reading, with
   on-demand generation only as an overflow fallback.
4. **Unit of content.** One card per paper (kept) / threads of related papers (rejected as a forced
   structure; at most an occasional item type if threads emerge naturally) / shorter cards
   (rejected: the five slides are what make the card teach, and they give the reader things to
   ask about in the Claude deep dive).
5. **How the feed knows the reader.** Subfield affinity / taste vector / readable interest profile
   updated from gestures / random within the quality bar (exploration).
6. **Where state lives.** Server with database and API / **phone holds gestures, profile and
   ranking; the backend only produces cards**.
7. **Card quality once the app is live.** Not in the original plan. Gestures that reflect card
   quality (reaching the last slide, sharing to Claude, early swipe-away), compared per prompt
   version on similar papers, give a live quality score without the reader rating anything.

## Components to cut or add

| Could cut | Why |
|---|---|
| Server-side maths SVG (S3) | Maths can render natively on the phone |
| Self-hosted embeddings (S2) | Semantic Scholar serves paper embeddings |
| Separate full-text check | Merge into context gathering or card writing |
| Fixed top-100 nightly hooks | Adaptive batch sizes generation to reading |
| VPS + Postgres + API | If the phone holds state and a nightly job writes files |

| Missing | Why |
|---|---|
| Context gathering | Likely the biggest card-quality lever |
| Judge + eval harness | Needed for calibrated judging and prompt optimisation |
| Live quality loop from gestures | Quality signal without rating chores |
| Related papers in triage | Abstract-only novelty judging is weak |
| Hype safeguards for the curated lane | See below |

## Four end-to-end shapes

| | A. Original plan | B. Lean serverless | C. Editor agent | D. Hybrid (chosen direction) |
|---|---|---|---|---|
| Candidates | Firehose + triage | Curated-first | Curated + firehose | Two lanes |
| Writing | Nightly batch, prompt only | Just in time | Agent researches, then writes | Context step + Citations; nightly batch sized by reading and budget |
| Ranking | Server affinity | Phone | Server | Phone, readable profile |
| Infra | VPS + Postgres + API | Actions + storage | VPS | Actions in a private repo + private storage; VPS only if needed |
| Quality loop | Manual eval | Gestures | Manual | Judge + gestures + optimiser |

## Keeping the curated lane free of hype

Curation decides what gets *considered*, never what *passes*. Safeguards:

1. **Same bar for every item.** Curated items go through the same triage, substance check and
   faithfulness check as firehose items. A signal can nominate; it can't approve.
2. **Signals weighted by kind.** Expert editorial (News & Views, Perspectives, APS Viewpoints,
   Quanta) and awards count most; community popularity (HF upvotes, Hacker News) counts least and
   is capped, since it is AI-centric and reacts to buzz.
3. **Popularity alone is never enough.** An item nominated only by community signals needs a
   second, independent signal (expert coverage, influential citations) or a short waiting period
   before it can enter.
4. **Hype checks in triage.** Claims stronger than the evidence, company-only benchmarks,
   press-release language, no paper behind the claim. Every card states its evidence level.
5. **Clusters count once.** Ten outlets covering one announcement are one signal, not ten.
6. **Fixed field rotation** stops a hot field (usually AI) from taking over the feed.
7. **Monitor the mix.** The run log records which signal nominated each shipped item, so a drift
   toward popularity-driven items is visible.

## Waiting time

The feed only shows items whose full carousel was written overnight, so the reader never waits.
There are no LLM calls at runtime. On a very heavy day the feed continues with already-written
classics, reviews and older items. An on-demand fallback (~9 s per card, measured in #13) is added
only if usage shows it's needed.

## Settled since this survey
See `DECISIONS.md`, 2026-12-03 "Design review outcome": private-repo Actions + private storage;
Citations with labelled-line output (structured outputs can't be combined with Citations);
context = commentary + concept background; budget hard cap; gesture-based card quality measured
inside entered carousels with per-paper randomised prompt versions.
