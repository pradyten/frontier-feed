# Requirements

Source of truth for what frontier-feed is and why. Changes are logged in `DECISIONS.md`.
Last updated: 2026-12-03.

> **Under revision.** The architecture direction of 2026-12-03 (`DECISIONS.md`, research in
> `docs/research/`) changes §7–§9 and §11. Where they conflict, the decision log wins; these
> sections are rewritten together with `docs/implementation-plan.md`.

## 1. Goal and principles

A personal Android app that feeds a steady stream of vetted, genuinely interesting papers
across tech, physics and maths through an Instagram-style swipe feed. The aim is
curiosity-driven breadth, not industry news and not career needs.

- **Interesting over important.** Items are ranked on how surprising, substantive and
  consequential they are (what becomes possible if the result holds; for maths, what it
  unlocks). No field is weighted above another.
- **Variety by design.** The feed rotates across fields, item types and sources.
- **No hype.** Discovery leans on expert curation and time-tested signals, not headlines.
- **Truth first.** Every claim on a card traces to the paper; cards that can't be verified don't ship.
- **Only the healthy parts of Instagram.** Low-friction swiping, depth on demand, implicit
  feedback. No time-maximising metrics, no social features, no notifications, no feed narrowing.
- **Deep dives happen in Claude.** One tap hands a paper to the Claude app.
- **Personal tool.** Single user, phone only, no accounts.

## 2. Scope

In scope: tech, physics and maths.

| Area | Includes |
|---|---|
| Computer science and AI | ML, theory of computation, systems, graphics, robotics, autonomous driving |
| Electrical engineering | Chips and semiconductors, telecom and signal processing |
| Physics | All branches incl. quantum, condensed matter, astrophysics, high-energy, energy physics |
| Maths | Pure and applied |
| Space and aerospace | Propulsion, spacecraft, instrumentation, planetary defence |
| Infrastructure and construction tech | Small bucket |

**Interfaces rule:** a biology or chemistry paper qualifies only when its core idea is
computational, physical or mathematical.

Out: chemistry, biology and economics beyond the interfaces rule; consulting reports; company
filings and earnings calls; patents; telecom standards.

## 3. Content

| Type | What | Qualifies when |
|---|---|---|
| Frontier | New papers | Pass triage, full-text check and faithfulness check |
| Classic | Older landmark papers | Still relevant now: high recent citation velocity, or cited often by current frontier work |
| Review | Survey articles | Same quality bar |

- Recency is not a filter. Classics and reviews start at about 1 in 5 items; the ranker adjusts.
- Classics in the reader's strong areas are down-weighted at cold start (from the reader profile)
  until "already know this" feedback takes over.
- **Junk, filtered:** incremental-only results, salami-sliced papers, paper mills and predatory
  journals, AI-generated filler, press claims without a paper. Not rejected for being unbuildable.
- **Paywalled papers** are allowed: card built from abstract plus expert commentary, labelled
  "abstract only", with a ranking penalty.

## 4. Sources

**Pools:** arXiv (physics, maths, CS, EE); journals via OpenAlex and Crossref (full text via
Unpaywall when open access); conferences (OpenReview, CVPR, STOC/FOCS, SIGGRAPH, RSS/CoRL, Hot
Chips); technical reports (NASA NTRS, OSTI, CERN); industry research labs; review venues
(Reviews of Modern Physics, Physics Reports, Annual Reviews, Bulletin of the AMS, ACM Computing
Surveys, Nature Reviews Physics); bioRxiv and ChemRxiv for the interfaces rule only.

**Signals:** expert commentary (Quanta, APS Physics, Nature News & Views, Science Perspectives,
Physics World, IEEE Spectrum), expert blogs, OpenReview scores and selections, best-paper and
test-of-time awards, community (Hugging Face Daily Papers, alphaXiv, Hacker News), citations
(OpenAlex, Semantic Scholar: influential citations, recent citation velocity).

All sources are accessed by direct API calls or feeds from the pipeline. Rate limits are
budgeted (OpenAlex and Semantic Scholar keys from day one; slow backfill rather than bursts).

## 5. Surfaces and card format

- **Feed:** full screen, one item at a time. Swipe up for the next item, sideways for depth.
- **Carousel per item:**
  1. Hook: key figure (or typeset key statement), headline stating the result, one-line
     consequence, tags (field, year, evidence level, type) and a short why-picked tag.
  2. The idea. 3. How it works. 4. What it shows, and its limits.
  5. Where it leads: connections, open questions, paper link, share to Claude, save.
- **Slides never scroll internally.** Card text is limited by characters sized to the phone screen.
- **Cards arrive from the server as structured slides**; the app renders whatever it receives, so
  card content changes never need an app update.
- **Explore:** grid of fields and subtopics, each opens a feed limited to it.
- **Saved:** collections.
- **Daily marker:** soft divider after today's best frontier items; the feed continues with
  classics, reviews and exploration.
- **No backlog:** unsaved items expire quietly; the feed is ranked best-first.
- **No notifications.**
- Visual direction: `design.md`.

## 6. Gestures and feedback

| Gesture | Meaning | Signal |
|---|---|---|
| Share to Claude | Wanted to go deeper | Strongest positive |
| Double-tap | Fascinating | Strong positive |
| Save | Keep it | Strong positive |
| Open the paper | Wanted the source | Strong positive |
| Reach the last slide | Fully engaged | Strong positive |
| Swipe sideways | Interested | Positive |
| Swipe up within ~2 s | Not interesting | Negative |
| Long-press | Not interesting / junk / already know this | Explicit negative with reason |

Dwell time counts only relative to card length. **The reader is never asked to rate papers.**
The ranker learns only from normal use.

## 7. Ranking

- **Per-subfield affinity scores** updated from gestures, combined with the item's prior score.
  (A contextual bandit is not used; see DECISIONS 2026-12-03.)
- **Coverage is fixed, not learned:** fields rotate on a schedule; the ranker only chooses within
  a field's turn. Item type and source also rotate; no long runs of either.
- **Exploration slots:** about 20% of items are chosen outside current affinities.
- **Capped signals:** citations, recency and expert signals each have a ceiling so none dominates.
- **Slow interest decay:** older feedback fades with a half-life of roughly 1–2 months.
- **Empty field:** if a field has no qualified new item, its turn goes to that field's classics or
  reviews; if none, the field is skipped that round. The quality bar is never lowered to fill a slot.
- **Spacing:** near-duplicates and closely related items are kept apart; related items return
  days later.
- **Why-picked tag** on every card (e.g. "Quanta pick", "exploring", "still cited").
- **Cold start:** prior score only, until enough gestures accumulate.

## 8. Pipeline

Nightly batch (Batch API):
1. Pull new items from pools and signal sources.
2. Merge duplicates (DOI, arXiv ID, OpenAlex ID; embeddings for near-duplicates).
3. Attach signals (commentary → paper via links, LLM fallback).
4. Free filters: scope, interfaces rule, junk sources.
5. Haiku triage on abstracts: idea clarity, surprise, consequence, substance vs incremental, junk flags.
6. Prior score from triage and capped signals.
7. Text extraction: arXiv HTML first, then LaTeX source, then PDF parser (choice by spike).
8. Full-text check on the top ~5%: confirms substance, picks the key figure.
9. Weekly classics job: older papers still heavily cited, especially by current frontier work.
10. Cards: slide 1 for the top ~100 with Sonnet (from the abstract); full carousels for the top ~30
    with Sonnet.
11. **Faithfulness check:** every number and claim in a card references a source passage; a Haiku
    pass rejects mismatches. One rewrite, then drop.

On the phone: next ~10 items prefetched; depth slides generated on demand when the reader
swipes sideways on an item without a full carousel; gestures logged and fed to the nightly
ranker update.

Figures: from arXiv HTML. Papers without HTML show the typeset key statement instead.

**Retention:** unseen items expire after about 90 days; anything the reader engaged with is kept.

## 9. Tech stack

- Android: Kotlin, Jetpack Compose (VerticalPager with a HorizontalPager per item), Coil, Room,
  WorkManager, share intent to Claude. Installed as an APK from GitHub Releases.
- Backend: Python on a small VPS, Postgres with pgvector, scheduled jobs.
- Models: Claude Haiku 5.5 (triage, faithfulness), Claude Sonnet 5.5 (hooks, cards). Local
  open-source embedding model on the VPS CPU.
- Maths rendered to SVG on the server.
- Single-user API token; monthly spend limit set in the Anthropic console.

## 10. Budget

Lean plan, about $20–30/month at list prices, lower with the Batch API: triage ~$8–10,
full-text check ~$6, cards and hooks ~$17, faithfulness ~$1–2, embeddings $0 (local),
hosting $5–6. Confirm prices before building.

## 11. Card prompt

Locked version: `prompts/card_v4.txt`. Principles: truth first; inform, don't sell; explain with
the field's real concepts; every sentence carries information; concept budget of two new
concepts; limits are part of the result. Reader profile is injected from
`config/reader_profile.local.yaml`.

## 12. Out of scope

iOS, web or laptop versions; in-app explainer; notifications; social features; news tracking
and hype tracing; prerequisite ladders; asking the reader to rate papers.
