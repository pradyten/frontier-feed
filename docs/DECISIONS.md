# Decision log

Newest first. Each entry: the decision, why, and what it replaces. Entries override older text
anywhere else in the repo.

---

## 2026-12-03: Card prompt v6 replaces v4 (pending eval)
**Decision:** `prompts/card_v6.txt` replaces v4, with effort `medium`. v6 = v5 + two example
cards + small rule fixes. v5 (`card_v5.txt`) was an intermediate step and never locked.
- From v5: headlines readable before the card (no symbols, units or undefined terms); "explain why,
  not only what"; "mechanism, not apparatus"; 80-word slide caps treated as ceilings.
- New in v6: two example cards from the pilot, both in fields far from the reader's background and
  rated good by the owner, as density calibration (not templates); at most three numbers in the
  result slide; far from the reader's background the card covers what was found and why it matters
  and leaves field detail to the deep dive; no meta-commentary about the model or its input.
- Effort `medium` (adaptive thinking): `high` did not improve compliance or the owner's ratings and
  costs ~$21/month vs ~$12 for carousels (#9, #10).
- Word caps, concept count and number count are enforced in code by the pipeline (check, one
  rewrite), not by the prompt alone.
v6 locks once its eval run passes the owner's skim.
**Why:** v4 on Sonnet 5.5 was accurate but too technical. v5 fixed headlines and the why (owner:
"clearly better") but cards in fields far from the reader still stacked jargon and numbers, at
both `medium` and `high`. Principles alone did not convey how much to leave out; the owner rated
the pilot cards (written by the product channel) as the target style, so examples show it.
**Replaces:** v4 as the locked card prompt.

## 2026-12-03: PR review and merge from the product channel
**Decision:** The owner reviews PR diffs with the product channel (usually on a phone); the product
channel squash-merges only after the owner explicitly approves in chat. `main` is protected by the
`protect-main` ruleset (PR required, 0 approvals, no force push, no deletion); squash merge only.
**Why:** Development continues without the owner at a laptop; no change reaches `main` unreviewed.

## 2026-12-03: Public repo; personal data stays out
**Decision:** The repo is public. The reader profile, app data, secrets, paper text and generated
cards are never committed (see the privacy rule in `CLAUDE.md`).
**Why:** Portfolio value and free CI, without exposing anything personal or copyrighted.

## 2026-12-03: Milestones re-cut to get the app into use early
**Decision:** M0 card check → M1 pipeline + bare-bones feed → M2 full app → M3 ranking → M4 polish.
**Why:** Real usage will show what matters faster than more planning. Ranking sophistication waits
for usage data.
**Replaces:** M1 pipeline, M2 app shell, M3 ranking, M4 polish (app came late).

## 2026-12-03: Ranker simplified
**Decision:** Per-subfield affinity scores plus fixed rotation and exploration slots. No contextual bandit.
**Why:** One user produces roughly 50–150 gestures a day; a bandit is overbuilt for that. Simpler
is easier to build, debug and explain. Can be upgraded later if the feed feels stale.
**Replaces:** contextual bandit with Thompson sampling.

## 2026-12-03: The reader is never asked to rate papers
**Decision:** No active-learning rating prompts, and no review-mode ratings feeding the ranker. The
ranker learns only from normal gestures. Prompt changes are checked mostly automatically (faithfulness
check + LLM grader on a fixed set); the reader skims ~10 cards only when a prompt changes.
**Why:** The owner doesn't want periodic rating chores.
**Replaces:** review-mode ratings seeding cold start.

## 2026-12-03: Additions from the prior-art review
**Decision:**
1. Faithfulness check: cards reference source passages; a Haiku pass rejects mismatches (one
   rewrite, then drop).
2. Text extraction: arXiv HTML first, then LaTeX source, then a PDF parser. No PDF figure cropping
   in v1; papers without HTML show the key statement instead of a figure.
3. Why-picked tag on every card.
4. Capped ranking signals.
5. Rotate item type and source, not just field.
6. Slow interest decay (half-life ~1–2 months).
7. Retention (unseen items expire ~90 days; engaged items kept) and API budgets (OpenAlex and
   Semantic Scholar keys; slow backfill).
8. Cards delivered as structured slides from the server.
9. Slides never scroll internally; card text has character limits sized to the screen.
**Why:** Gaps found by reviewing similar open-source projects (PaperScroll, PaperTok, Scholar Inbox,
arxiv-sanity-lite). PaperScroll is MIT-licensed; its arXiv HTML figure and OpenAlex enrichment code
may be reused with attribution. zotero-arxiv-daily is AGPL: ideas only, no code.

## 2026-12-03: Empty fields, abstract-only cards
**Decision:** A field with no qualified new item gives its turn to its classics or reviews, else is
skipped; the bar is never lowered. Abstract-only (paywalled) cards get a ranking penalty.

## 2026-12-03: Direct API calls, no MCP servers
**Decision:** The pipeline calls arXiv, OpenAlex, Semantic Scholar and other sources directly. Paper
MCP servers are not used, in the pipeline or as dev tools.
**Why:** MCP puts an LLM in the loop of a deterministic batch job; the existing servers wrap the same
APIs and add nothing for this use case.

## 2026-12-03: Keep Claude models; local embeddings only
**Decision:** Haiku 5.5 and Sonnet 5.5 stay. Embeddings run locally on the VPS CPU.
**Why:** With the Batch API, model spend is ~$13–15/month; local LLMs need a GPU (laptop on every
night or a GPU server) costing more than they save, and local models trail current frontier models in
quality. Card quality is the product. Embeddings run free on CPU with no quality loss.

## 2026-12-03: Working protocol
**Decision:** The product channel (a Claude chat with the owner) decides; Claude Code engineers; the
repo is the only channel between them (`requirements.md`, this log, `from-product` and
`needs-decision` issues).

## 2026-12-03: Hooks written by Sonnet
**Decision:** Slide 1 is written by Sonnet from the abstract, not by Haiku.
**Why:** Slide 1 is the most-read text in the app; from the abstract alone it costs ~$2/month extra.

## 2026-12-01: Card prompt v4 locked
**Decision:** `prompts/card_v4.txt`. Built from a reader model and principles, no example outputs.
Concept budget of two concepts outside the reader profile. Hooks state the result plainly, then
what it makes possible.
**Why:** Pilot of 9 cards: v1 hooks read as flashy and assumed too much background; an
over-simplified fix felt patronising. v3/v4 passed 5 of 6 cards on fields it wasn't tuned on; the
one failure passed after the concept budget was added.

## 2026-12-01: Visual direction
**Decision:** Light theme, near-white ground, near-black ink; a colour per field; Bricolage
Grotesque headlines, IBM Plex Sans body, IBM Plex Mono metadata; actions in a row under the text.
**Replaces:** dark mode with blue accents.

## 2026-11-30: Interestingness includes consequence
**Decision:** Triage scores what becomes possible if a result holds (for maths: what it unlocks).
Hooks lead with consequence, never with the demo.

## 2026-11-30: Native Android, phone only
**Decision:** Kotlin + Jetpack Compose. No iOS, no laptop app, no in-app explainer (deep dives go to Claude).

## 2026-11-30: Lean budget with the Batch API
**Decision:** ~$20–30/month at list price; nightly work uses the Batch API.

## 2026-11-30: Only the healthy parts of Instagram
**Decision:** Swipe feed, carousel depth, implicit feedback. No notifications, no social features,
no time-spent metric; fields rotate so the feed doesn't narrow; soft daily marker.

## 2026-11-30: Content mix and scope
**Decision:** Frontier, classics (only if still relevant) and reviews; tech, physics and maths plus
the interfaces rule. Dropped consulting reports, filings, patents and standards.
**Replaces:** daily industry white-paper feed (original idea).

## 2026-11-30: Goal is curiosity-driven breadth
**Decision:** Interesting over important; no field weighted higher; variety; no hype.
**Replaces:** staying current on the tech industry.
