# Decision log

Newest first. Each entry: the decision, why, and what it replaces. Entries override older text
anywhere else in the repo.

---

## 2026-12-03: Architecture direction (provisional until the implementation plan)
**Decision:** Direction D from `docs/research/architecture.md`:
- **Two candidate lanes:** a curated lane (expert commentary, awards, community signals) for most
  of the feed and a firehose lane for unknown work. Curation nominates; it never approves. Every
  item passes the same triage, substance and faithfulness checks, with the hype safeguards in
  `architecture.md`.
- **Context gathering before card writing:** commentary, related work, why it matters. Card claims
  grounded with the Citations API (or the planned Haiku check if Citations doesn't fit).
- **Adaptive nightly batch:** full carousels are generated overnight, sized from recent reading,
  and prefetched, so the reader never waits in normal use. On-demand generation is only an overflow
  fallback.
- **Five-slide cards stay.** The owner learns from the full carousel and uses it to know what to
  ask in the Claude deep dive; shorter cards are rejected.
- **State on the phone:** gestures, interest profile and ranking live on the phone; the backend
  produces cards. Serverless (GitHub Actions + private storage) vs a small VPS is settled in the
  implementation plan.
- **Quality loop:** a judge calibrated on the owner's development-phase ratings, automatic prompt
  optimisation against it, and live card-quality signals from normal gestures once the app is in
  use.
**Why:** The research in `docs/research/` showed the original plan was one of several coherent
shapes; D keeps a predictable pipeline while adding the context step that likely made the pilot
cards better, removes rating chores after launch, and keeps personal data on the device.
**Replaces:** parts of `requirements.md` §7–§9 and `architecture-brief.md` components 8, 10–16
where they conflict. Those documents are revised with the implementation plan.

## 2026-12-03: Rating is fine during development, never once the app is live
**Decision:** The owner rates cards while prompts and the judge are being developed. Once the app
is in use, the reader is never asked to rate anything; quality comes from the judge and gestures.
**Refines:** "The reader is never asked to rate papers" (2026-12-03).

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
