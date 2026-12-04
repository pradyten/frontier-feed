# Research: whole-flow architecture

Written by the product channel, 2026-12-03. Companion to `components.md`: instead of options per
component, this looks at which components should exist at all and how they fit together. The
chosen direction is recorded in `DECISIONS.md` (2026-12-03, "Architecture direction").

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
| Writing | Nightly batch, prompt only | Just in time | Agent researches, then writes | Context step + Citations; adaptive nightly batch |
| Ranking | Server affinity | Phone | Server | Phone, readable profile |
| Infra | VPS + Postgres + API | Actions + storage | VPS | Actions + private storage; VPS only if needed |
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

The full carousel for an item is written before the reader needs it. The nightly batch is sized
from recent reading (e.g. the last week's carousel count plus a margin), and the phone prefetches
ahead. On-demand writing only happens on unusually heavy days, when the reader goes past what was
prepared. Then the next card takes as long as one Sonnet call (to be measured in the eval; the
order of tens of seconds) while later ones prefetch in the background.

## Open questions for the implementation plan
- Serverless (Actions + private storage) vs a small VPS: whatever needs a live endpoint
  (on-demand cards, gesture-driven profile updates) decides this.
- Context gathering: which sources (commentary links, Semantic Scholar related papers, web search)
  and its cost per card.
- Citations API vs structured outputs: verify compatibility on the direct API.
- How to separate "interesting paper" from "good card" in gesture-based quality.
