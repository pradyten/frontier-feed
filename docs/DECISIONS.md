# Decision log

Newest first. Each entry: the decision, why, and what it replaces. Entries override older text
anywhere else in the repo.

---

## 2026-12-17: Claims vs evidence in the card gate (#38)
**Decision (owner, on #38, 2026-12-16; wired into the night by PR #70):**
- **Limits get their own block** on the result slide ("what it shows, and its limits"): the cited
  claims note and the paper's stated limitations the card lacks, ~40 words
  (`claims.limits_block_words`). The writer's result text keeps its full cap and is never trimmed.
  The phone shows the block as its own paragraph below the result.
- **The note can't be verified** (quotes not found, or its span check fails or isn't answered by
  publish): the card is kept, downgraded, with no note and `claims.unverified_claim: true`
  (`on_note_failure: downgrade`).
- **The check itself fails** (request errored or expired, truncated or unparsable answer): never
  shipped unchecked. Retried in the next round, up to `claims.max_retries` (1) a night; then, or at
  publish, the card is **held** for the next night (`on_check_failure: hold`), where the check is
  asked afresh and the paid card is reused.
- **"Ranked lower" means lower in the bundle:** the night orders its bundle by prior score, highest
  first. The phone ranks a group's cards by bundle order before prior score, so this is where the
  downgrade penalty (and the abstract-only penalty) takes effect.
- **Budget:** the check runs in the night's card rounds as Message Batches and is booked as card
  spend, so the measured cost per kept card includes it. Until that is measured, the pacer adds the
  check's estimate for its model (`claims.est_usd_per_card`) to `budget.cost_per_kept_card_usd`.
- **Still open:** the checker model (Haiku vs Sonnet) and turning `publish_prefix` to "" (real
  cards on the phone, M1c) wait for the dev claims eval and the owner.
**Why:** v7 deletes what it can't cite, so stated limitations went missing (2026-12-06), and
overclaiming has to be caught at the card stage with the full text (2026-12-05).
**Replaces:** the earlier #38 draft's limits sharing the result slide's cap, and `NoClaims` as the
night's claims hook (2026-12-17 "Cards in the nightly job").

## 2026-12-17: News & Views from research databases, never nature.com; Doctor Penguin dropped
**Decision (owner, after the first Dev run; PR #83, issues #82, #85):**
- **No nature.com pages from the job.** nature.com serves GitHub's runners a bot-check page
  (curated-measure Dev run: page 1 of the Nature Medicine and NMI listings was 3 kB with no
  articles). We don't route around the block. Journal News & Views come from **OpenAlex**: works in
  the journal's source of `type:other`, with the companion paper from `referenced_works` (the
  newest reference). Crossref references are the fallback. Values are in config (`sources`,
  `curated.lookback_days`, `curated.companion_max_age_days`, `curated.no_fetch_hosts`).
- **Applied to all `nature_archive` sources.** The adapter is removed. Nature Medicine and NMI N&V
  run on OpenAlex now. Nature's own N&V and Research Highlights can't be told apart from Nature's
  news in OpenAlex or Crossref (measured), so `nature_news_views` is configured but off and
  `nature_research_highlights` is removed until the owner decides (#85).
- **Doctor Penguin is dropped** (#82). Substack refuses the runners (403), and it hasn't posted
  since 22 Jul 2026.
- **Silent curated sources alert:** a source with no usable items for `zero_alert_nights` nights
  in a row (default 14; per source for slower ones) opens "Curated source silent: <name>".
**Why:** the nightly job only runs on GitHub's runners, so a source that blocks them gives
nothing, silently. Databases are the official route to the same pieces.
**Replaces:** the `nature_archive` HTML listing (#74, #76) and Doctor Penguin in the 2026-12-16
entry below.

## 2026-12-17: Phone settings file (cards/app-config.json)
**Decision (#59 plan review, owner):**
- The job writes `cards/app-config.json` at publish, from `config/pipeline.yaml` only: the active
  groups' names, shares and colours (`fields.active.<group>.{share, color, text_color}`) and the
  `app` section (quick swipe-away, unseen expiry, seen-until rule, figure size cap). Contract:
  `schemas/app-config.schema.json`.
- **AI in pharma and health keeps magenta `#B5179E`** (design.md had no colour for it).
- **A seen card stays in the feed until the next night's bundle arrives** (`app.retention.seen_until:
  next_bundle`), unless it's saved; "Not interesting" and "Junk" still remove it at once.
- The file goes next to the night's bundle, so it is under `review/` until #38 ships, like real bundles.
- **Double-tap "fascinating" is dropped.** A tap on a sentence opens its source at once (no
  double-tap delay). The ranker learns from saves, deep-dive taps, dwell and swipes.
- **"Deep dive in Claude" shares only the paper's title and link.**
**Why:** phone tunables change without a new app build; one source of truth for shares and colours.
The owner goes straight to a deep dive when a card is fascinating and wouldn't remember to double-tap.
**Replaces:** the plan's "session" rule for seen cards, design.md's missing health colour, and
requirements.md §6's double-tap row.

## 2026-12-17: Cards in the nightly job: rounds of batches, carry-over, review folder
**Decision (#57, engineering; for the owner's review on the PR):**
- The night runs the V7 card code unchanged, by replay over Message Batches. Concept picks go
  through a batch too, not a synchronous call (#55: the night uses batches only).
- A card takes **5 rounds** when it passes first time and up to ~10 with a trim and a rewrite.
  - Each run may wait on its batch in-process for up to `cards.night.run_budget_minutes` (8), but
    only when the batch can be expected to end within that time. The expectation is tonight's
    measured median round time, else `round_minutes_estimate` (5).
  - Extra Actions minutes, estimated: **worst case ≈ 24–56 a night** (3–7 collect runs each
    using the full 8 minutes), ≈ 700–1,700 a month. The worst case alone could pass the 1,500
    target. Typical, if most small batches end within minutes: ≈ 8–16 a night. The run log's
    minutes decide; `run_budget_minutes` is the knob.
- A real night without the private reader profile writes for the example reader. It is counted
  (`profile:example`) and alerted once a night ("Cards built with the example profile"), never
  failed (config `alert_on_example_profile`).
- A night with nothing to write (no pick, nothing carried) gets a status note ("No new picks last
  night"), not the "Night published no cards" alert. Until S5 this will be most nights.
- No expert-commentary document yet: a deviation from locked V7, open as #84 (needs-decision).
- **Unfinished work is carried, not lost:** cards #38 holds, papers stopped by the budget or the
  deadline, and picks the pacer didn't reach. Paid answers are cached, so the next night doesn't
  pay for them again.
- Real bundles go to `review/` in the cards bucket until #38 ships (M1c).
**Why:** the deadline, the monthly cap and #38's `held` all leave work mid-way; dropping it would
waste paid calls and expert picks the watch list makes only once.
**Replaces:** the plan's "concept picks (Haiku, sync)" before the cards round.

## 2026-12-16: Curated sources for AI in pharma and health
**Decision (#51):**
- **Added as tier 1:** Nature Medicine News & Views and Nature Machine Intelligence News & Views
  (the existing `nature_archive` adapter; config only).
- **Added as tier 4:** the Doctor Penguin newsletter (Substack RSS).
- **Held** until measured from the owner's machine: NEJM AI editorials, JAMA Invited Commentary,
  Lancet Digital Health Comments. The November `curated.signals` / `curated.attach` check runs
  there too.
- **Not added:** Nature Biotechnology, NRDD Research Highlights, npj Digital Medicine Comments,
  *Ground Truths* (Topol), *The Signal*.
**Why:** health AI has no high-volume curated source; every candidate measured at ≤1 in-scope
item a week. These three link the paper they cover and cost nothing. The group still comes mostly
from the firehose.
**Replaces:** "no curated health-AI source yet" in the implementation plan.

## 2026-12-16: AI and ML journal lane dropped; nightly runs triggered externally
**Decision (#55, PRs #66, #68, #69):**
- **AI and ML no longer fetches journal articles.** AI and ML comes from arXiv and the curated
  lane. Config: `journals: false` on the AI and ML group.
- **AI-first journal papers with a health angle come back** through one extra filter on the
  pharma and health journal lane (to be built; ≈ $0.10 a month, estimated). They used to arrive
  through the AI journal lane.
- **Robotics, quantum and space keep their journal lanes.**
- **Nightly runs are started by an external scheduler** (a Cloudflare Workers cron trigger calling
  `workflow_dispatch` with a token that can only run workflows in the private job repo), not by
  GitHub's own cron. GitHub's own cron stays only as a fallback, if it's kept at all.
**Why:**
- The AI journal lane was about 7,000 papers per 14-day look-back (measured), mostly overlapping
  arXiv, and it roughly doubled junk-filter spend. Without it the junk filter is ≈ $3–4.5 a month
  (estimated).
- The health-angle papers sit in one of the three main fields, so losing them was not intended.
- On real nights since Dec 12, GitHub's cron started submit runs 11–16 hours late and fired about
  1 of 9 collect runs a night (measured), even on plain UTC schedules. Cards would not be ready by
  morning.
**Replaces:** journal fetching for every active group; GitHub cron as the nightly scheduler.

## 2026-12-07: Space slot = astrophysics and cosmology; junk filter scope checks
**Decision (#54, PR #63):**
- The small-slot space group is **Space, astrophysics and cosmology**: what's out there.
  - **In:** black holes (incl. Hawking radiation), dark matter and dark energy, the expanding
    universe, the early universe and CMB, gravitational waves, galaxies and stars, exoplanets,
    planets and moons; theory as well as observation. Space missions count when the mission is the
    story.
  - **Out:** rocket and spacecraft engineering, telescope and detector engineering, space plasma
    and heliophysics.
  - Shares the ~15% slot with quantum.
- **Junk filter v1 scope checks:** pharma and health (AI or ML is the core contribution), quantum
  (quantum computing and information), and space as above. AI and ML has no scope check: it lets
  through ~1% of non-technical essays rather than drop real technical papers.
**Why:** the reader's interest in space is the science of what's out there, not rockets. Measured:
the space group keeps 72% of arXiv papers, about 1,400 papers a week, about $0.60 a month of triage.
The whole junk filter is about $3–4 a month.
**Replaces:** "Space and aerospace: propulsion, spacecraft, instrumentation" in the small slot.

## 2026-12-06: Implementation plan approved; prompt evals stay out of CI
**Decision (#5, #48):**
- The implementation plan's outline was approved; `docs/implementation-plan.md` now holds the full
  plan.
- **Storage: Cloudflare R2,** three buckets (`ff-cards`, `ff-sync`, `ff-job`). The job meters R2
  use and alerts well before the free limits; no silent bill (#48).
- **Phone credentials:** two tokens in one QR code, read-only on `ff-cards` and read-write on
  `ff-sync`, 1-year expiry with a 30-day reminder, Keystore-encrypted (#48).
- **Actions minutes:** designed for ≤ ~1,500 a month, no payment method on GitHub, measured in M1.
  If it runs high: cut in-process polling first, then make collect runs sparser (#48).
- **Cards a day:** `requirements.md` §10 is updated once S5 and #38 have measured their costs (#48).
- **Prompt PRs don't run the eval in CI.** The PR description carries the eval summary (card
  prompts: the card eval on the dev set; other prompts: the eval named in their issue), enforced by
  the hard-rules check (#29). No API key goes into public-repo CI.
- **No Anthropic key on the phone, ever.** The phone's only credential is for storage, scoped to
  this app's buckets and revocable.
- **Reading state must survive losing the phone:** gestures, saves, concept state and ranker state
  sync to private storage and restore onto a new phone.
- **Failures are visible:** a failed night, or one that publishes no cards, shows on the status
  screen and opens an issue in the private job repo.
**Why:** a public repo's CI can't safely hold the key or spend per PR; the phone is the device most
likely to be lost.
**Replaces:** architecture brief §18's "PRs touching `prompts/` run the eval on the dev set".

## 2026-12-06: Focus fields: a few active fields, widened over time
**Decision:**
- The goal is unchanged: curiosity, interesting over important, not a career tool. The feed
  surfaces papers worth a deep dive; deep dives (in Claude) are where most learning happens.
- **The feed draws from a few active fields at a time.**
  - **Equal shares:** AI and machine learning; robotics and self-driving; AI in pharma and health.
  - **A small slot:** space and aerospace, and quantum; starting ~15% of the feed together.
  - **Everything else in scope is paused,** not fetched until the reader adds it.
  - Shares are config, and the reader changes them.
- **Adding a field** is the reader's call, informed by the knowledge map's levels.
- **"AI in pharma and health"** = drug discovery, clinical and health data, medical AI: papers where
  AI or ML is the core contribution. Plain biology or medicine without an AI focus stays out.
- **Classics drop to ~1 in 15**, and only when surprising and still relevant; the ranker adjusts.
  Prerequisite ladders stay out of scope.
- **Exploration slots stay inside the active fields.**
**Why:** depth in a few fields within a couple of years beats thin coverage of every field over
many years; papers in the focus fields are the ones the reader wants to dive into. Narrowing also
concentrates the ~9 cards a day, cuts triage cost, and leaves S5 fewer fields to tune.
**Replaces:** "no field weighted above another" across all of scope; equal rotation over all
fields; classics at ~1 in 5; exploration toward barely-met fields anywhere.
**Follow-ups:**
- the implementation plan (#48): field groups, ingestion categories, journal lane;
- S5 (#35): active fields only;
- the private reader profile carries the reader's own context (never the repo).

## 2026-12-06: v7 locked; limitations come from the claims-vs-evidence check
**Decision (#45):**
- **v7 is locked as the card approach.** Held-out run: 16 of 20 cards kept, 97% of sentences cited,
  1 of 595 unsupported, about 9–11 cards a day at $25.
- The Opus judge preferred the older T1 cards, mainly because they stated more limitations and
  described the method more concretely. T1 cards were never fact-checked, and the judge sees only
  the abstract. v7 deletes statements it can't trace to the paper, including absences the paper
  never states. No cause diagnostic: no outcome would make us drop fact-checking (truth first).
- **The limitations gap goes to #38:** cards must carry the limitations the paper itself states,
  cited, plus a note when the paper's claims outrun its evidence. #38 stays required before cards
  reach the phone.
- From here, card quality changes come from live reading signals (§12), not more prompt experiments.
**Why:** truth first is the first principle. A judge that can't verify claims prefers cards with more
claims. The gap is real but narrow (stated limitations), and #38 addresses it with cited content.

## 2026-12-06: Card gate repairs instead of dropping; budget is monthly, not daily
**Decision (#43):**
- **Hook check by Opus, on the hook only** (headline and line, about $0.003 a card). Haiku and Sonnet
  agreed with Opus on hooks only about half the time, always on the strict side. Haiku still checks
  "understood" (83% agreement).
- **Word caps get a tolerance** (config, starting +15%). The owner doesn't mind a few extra words; the
  caps exist only so a slide fits one screen. A slide beyond the tolerance is trimmed (citations kept,
  the changed sentences re-checked), not dropped. The caps are tuned in M1 from on-phone fit.
- **Budget pacing is monthly:** unused budget from light days carries over within the month, so heavy
  reading days get more cards the next night. There's a per-night ceiling (config, starting 3× the
  even share). Unread cards stay in the feed until they expire. The $25 monthly cap stays hard.
- V7 re-scores the saved dev cards under these rules, reports measured cards per day, then runs the
  held-out lock.
**Why:** under the #40 rules only 3 of 20 cards survived (≈ 2 a day), though Opus passed 16 of 20.
Drops came from slides a few words over and a near-random hook check, and each dropped card had
already been paid for. Estimate with these rules: ≈ 10–12 cards a day.
**Replaces:** hard word caps; Haiku or Sonnet as the hook check; "Opus never per card"; the
15–20 cards/day estimate.

## 2026-12-05: Card gate: fail on what blocks understanding; replace terms, don't explain them
**Decision (#40, from V7's dev run):**
- The gate hard-fails only on an unreadable hook (including any undefined term in the headline or
  line), on what-and-why not conveyed, and on a slide over its word cap.
- Other undefined terms become rewrite hints. The rewrite replaces unneeded terms (names of
  baselines and models, notation, quantities the result doesn't need) with plain words, and explains
  only the concepts the result needs (usually 2–3).
- V7 reports cards per day affordable at the $25 cap; well under ~15 a day goes to the owner.
**Why:** "no undefined term, or drop" failed 20/20 dev cards (median 16 field terms per card), and it
conflicted with the concept budget. Rewrites tried to explain up to 9 concepts and overflowed the
slides. Most such terms aren't concepts worth learning. Measured cost was $0.083 per paper all-in,
with a third of it the Sonnet gate, which would afford only ~7–8 cards a day.
**Replaces:** "a card with an undefined term or notation gets one rewrite, then is dropped" (§12).

## 2026-12-05: No more card ratings; quality is learned live
**Decision:**
- The owner isn't asked to rate cards or papers, in development or in use, unless a specific decision
  can't be made without it.
- V7 is a technical check that confirms the assembled pipeline and locks the card approach:
  parsing, citations, checks, gate, cost per card, no regressions on held-out papers.
- The Opus judge is used without owner-label calibration. The gate model is picked by agreement
  with Opus (provisional).
- Card quality improves live, from reading signals: completion, drop-off, "explain this again",
  quick swipe-aways.
- The claims-vs-evidence check (2026-12-05, proven lane) becomes its own issue, required before
  real cards reach the phone in M1.
**Why:** the card approach was already locked (2026-12-04) to stop the churn, and the owner wants no
rating chores. Ratings had crept back in through the "50–60 owner labels" calibration line, which
contradicted that direction. Live signals reflect how the reader actually reads.
**Replaces:** requirements §12's owner-label calibration; "owner single-card ratings" in V7;
"rating during development is fine" in §1.

## 2026-12-05: S4 outcomes: related papers, journal lane, fields from the taxonomy
**Decision (from S4, #28):**
- **Related papers (#33):** not used in M1's junk filter. They never moved a score by more than 1,
  existed for only 47% of new papers, and added a slow Semantic Scholar dependency. Revisit only if
  S5's day-0 judge needs them.
- **Journal lane (#34):** narrowed by measurement. Keep the OpenAlex subfields with a worthwhile
  measured qualify rate (S4: condensed matter 41%, AMO and optics 33%, high-energy 18%, electronic and
  optical materials 13%, maths 12%), plus scope-needed subfields for thin groups (chips, space) for
  coverage. Config, re-measured monthly; per-venue list once several weeks of data exist. Shorter
  junk-filter prompt. Triage estimate: ~$5–7/month, down from ~$18.
- **Fields:** rotation groups are derived from OpenAlex subfields and arXiv categories (config),
  with no "Other" bucket for in-scope work. A paper's group comes from metadata.
**Why:**
- 37% of papers qualified under day-0 triage, so ranking has to come from elsewhere (proven lane).
- Journals qualified at 7% against arXiv's 46%; broad engineering and energy at 0–3%.
- "Other" was the largest field (35%) and held real in-scope areas (security, vision, optics, signal
  processing, systems).
- Model field labels flipped on 22% of repeats.
**Also:** no CI runs on PRs yet; a basic test workflow joins #29.

## 2026-12-05: Selection: don't judge importance on day 0 (proven lane)
**Decision:**
- **Two kinds of frontier pick.**
  - **Fresh:** days old, only on strong day-0 evidence: an independent expert pick (curated tiers
    1–4), or a confident, consistent day-0 judge.
  - **Proven:** weeks old, entering once post-publication signals clear a bar.
  - No fixed split between them; the ranker tunes the mix. The why-picked tag says which kind and why.
- **Watch list:** every junk-filter survivor is kept for a per-field window and refreshed nightly
  from free metadata (citations from other papers, influential citations, expert commentary, code
  reuse, journal acceptance, criticism). It enters as soon as it clears the bar, else expires.
  Windows and bars are tunable values set by measurement (S5), not chosen numbers.
- **Firehose triage becomes mainly a junk filter.** Field comes from metadata, not the model.
- **Day-0 judge setup:** authors and affiliations hidden; several judgements averaged; within-field
  comparison; short-list only.
- **Hype check moves to the card stage:** claims vs evidence on the full text; overclaimed →
  downgraded with a note, or dropped.
- **Selection is evaluated against later outcomes and blind agreement with experts,** not the
  reader's expertise. The reader judges interest only.

**Why:** the evidence (`docs/research/selection-quality.md`):
- **Experts disagree on new papers:** two NeurIPS committees disagreed on 23% of papers.
- **Single LLM quality scores are weak.** Averaging repeats roughly doubles their agreement with
  experts. Comparison beats absolute scoring. LLM judges show prestige bias when authors are visible.
- **Independent expert recommendation is the strongest early signal:** F1000 "exceptional" picks
  land in the top 10% cited ~73% of the time.
- **S4 matched this:** the hype flag and field labels were unstable on repeat, and the reader would
  open most top picks, so interest-matching is not the hard part; quality is.
- The goal is curiosity, not news, so a few weeks' delay costs little.

**Replaces:** "Haiku triage … with related papers" as the importance judge; the single frontier
type in requirements §3; hype judged from the abstract alone.
**Next:** S5 (new issue) sets the windows, bars and judge setup.

## 2026-12-05: Alignment review (owner + product channel)
A full review of goal, plan and directions after a long session. The goal and design hold; these
changes follow.

**Budget and card volume**
- Card count is not assumed. Cold start: as many cards as the paced budget allows (estimate
  15–20/day; T2 measured ~$0.023 per cited card at first attempt). With usage: items reached per
  day recently × a margin (starting 1.5×), capped by pacing. Budget not needed is not spent.
- End of feed shows a quiet "that's everything for today"; reaching it often signals the cap is
  limiting reading (then the existing notice and `needs-decision` flow).
- **Opus is evaluation-only.** The pipeline quality gate uses the cheapest model (Haiku or Sonnet)
  that agrees well enough with the Opus judge, chosen in V7. Running Opus per card would have
  cost an estimated $9–18/month.

**Cards (from T2, #19)**
- The evidence level is set in code from metadata and shown as a tag; the model no longer writes
  it (it caused 8 of 18 first-attempt failures in T2).
- Uncited sentence: checked against its slide's citations and takes them if supported; else
  deleted; then the quality gate; one rewrite, then drop. Every shown sentence still rests on a
  passage; cards aren't dropped over framing sentences.
- "Cite every sentence, the hook included" stays in the output format.

**Extraction (S1, #2):** settled: arXiv HTML → LaTeX source → journal structured full text (JATS,
open item for M1) → pypdf → abstract only.

**Before M1:** V7 (now also picks the gate model; judge calibration labels come from its dev run),
new **S4 selection spike** (does selection pick interesting, non-hype papers, and how many per
field per day), then the implementation plan. **S2 → M3, S3 → M4.**

**No hardcoding:** numeric thresholds are starting values in config with a reason and a tuning
signal (`architecture-brief.md`, "Tunable values"). The concept budget reads "the concepts the
result needs, usually 2–3".

**Why:** the $22 estimate predated T2's measured costs and an un-costed per-card Opus gate;
selection (half the product) had no test; the pre-M1 list had grown against the "app in use early"
decision; several fixed numbers contradicted the no-hardcoding direction.
**Replaces:** requirements §10's estimate; "judge's checks on every card"; "concept budget of 2–3";
S2/S3 as pre-M1 work; the PDF-parser-by-spike wording.

## 2026-12-05: How we work (owner + product channel + Claude Code)
**Decision:** `docs/how-we-work.md` defines the three-party workflow:
- **Roles:** who writes what; `docs-correction` PRs for factual fixes.
- **Flow:** issue → plan → build/verify → fresh-eyes subagent review → report → merge, with
  `plan-review` for big issues and a status line on every issue.
- **Issue format:** question, acceptance, check, budget, stop condition, out of scope, dependencies.
- **Flexible development budget:** up to $5 of API spend and 3 runs per issue freely; up to $10
  with a note on the issue; beyond that, ask. $30/month total for development. A separate development API key/workspace is
  recommended.
- **Rules for scope, research, evidence and reporting.**
- **Decision boundaries with examples.**
- **Hard rules to be enforced by hooks.**

`CLAUDE.md` gets a short "How to work" section that points to it.
**Why:** Claude Code ran unagreed experiment rounds because issues had no stop condition or
budget. The structure gives the engineer the same "think, research, use evidence, push back"
footing as the product channel, and makes the handoffs explicit.
**Also:** PaperScroll is MIT only up to 0.5.2 (PolyForm Strict from 0.6.0), so the earlier
"MIT-licensed" note below applies to ≤ 0.5.2 only.

## 2026-12-04: Card approach locked; reader model grows with the reader
**Decision:**
- **No more prompt experiments before M1.** Looking back over M0, only two changes clearly helped:
  v5's principles (headlines, why it matters) and expert commentary. The background rule, effort
  and examples barely moved anything, and concept background helped modestly. The approach is now
  fixed. **v7** = v5 principles + expert commentary + concept background + live concept state +
  Citations with the per-sentence check + a judge quality gate.
- **Judge quality gate:** jargon is enforced, not requested. An undefined term or notation, in the
  headline especially, gets one rewrite, then the card is dropped. (T1's "no" cards were jargon
  failures of rules that were already in the prompt.)
- **Reader model:** the static profile stays as is, and a **live concept state** grows with
  reading (rules in `requirements.md` §7). An explanation counts only when the reader reached its
  slide. Per-card concept statuses go to the writer, and a nightly per-field summary goes into the
  profile.
- **Far-field standard:** "partly" is an acceptable first-exposure result for concepts never met;
  repeated exposure turns it into "yes". "No" (jargon) is a failure.
- v7 gets one confirmation run on the dev set and one lock decision on the held-out set. After
  that, real usage drives changes.
**Why:** T1 (#18) owner reading: partly = concepts never touched (fine), no = jargon, yes = the
reader had read around the topic. So the levers are enforcement and accumulated exposure, not
more prompt rounds.
**Replaces:** "v7 is designed after…" open-endedness in requirements §11.

## 2026-12-03: Design review outcome (owner + product channel)
A full review of goal, components and architecture (research in `docs/research/`). Decisions:

**Architecture**
- **Two candidate lanes** (curated + firehose); curation nominates, never approves; every item
  passes the same checks. Source tiers, exclusions and the hype safeguards are in
  `requirements.md` §4 and `docs/research/architecture.md`.
- **Context gathering before card writing:** paper key sections (including results), expert
  commentary when it exists, and concept background (2–3 key concepts per card, Haiku-picked,
  short encyclopedia-style texts, cached). Expert commentary is adopted on the evidence of #13.
  Concept background is designed and still to be tested.
- **No LLM calls at runtime; no API key on the phone.** All writing happens in the nightly batch;
  the feed only shows fully written cards. An on-demand fallback via a small key-holding proxy is
  added only if usage shows the reader runs out of prepared cards (an on-demand card takes ~9 s).
- **Infrastructure:** the nightly job runs on GitHub Actions from a **private** repository (so logs
  stay private), with private object storage for cards and synced gestures. A VPS only if a live
  endpoint becomes necessary.
- **Phone:** ranking, concept tracking and the knowledge map run locally. Gestures sync to private
  storage so the nightly job can update the interest profile and choose cards. (Supersedes "gesture
  data never leaves the phone", which was never a requirement.)

**Truth and citations**
- Every card sentence traces to a passage in its input. Card writing uses the **Citations API**
  with labelled-line output (Citations and structured outputs can't be combined). Haiku checks each
  sentence against its own cited passage, and uncited factual sentences are flagged. One rewrite,
  then drop.
- Letting the model explain "background" from memory is rejected: in #13 it was barely used and
  can't be verified. Background comes from supplied text instead.

**Cards and learning**
- Five slides stay. Numbers only when they carry the result and the reader can interpret them
  (no fixed count).
- Concepts: explained in full ~3 times, then a short reminder ~3 times, then assumed known;
  refreshed after a ~2–3 month gap. Optional long-press "explain this again".
- Knowledge map per field: concepts met and familiar by teaching level (high school,
  undergraduate, graduate, frontier), plus OpenAlex topics met. Exposure only, never mastery;
  never a score.
- Criticism is classified (caveat / contested / disputed / retracted) with the actions in
  `requirements.md` §3.

**Budget**
- **Hard cap $25/month**, paced nightly; Anthropic console limit set to the same amount as a
  backstop. When reading demand exceeds the cap: a quiet feed line, a status-screen note and a
  `needs-decision` issue; the owner decides whether to raise it.
- Sonnet effort stays `medium` (`high` didn't improve compliance in #10 and roughly doubled card
  cost).

**Evaluation**
- Opus judge with yes/no criteria, both-order comparisons, trusted after ≥ ~80% agreement with
  50–60 owner single-card labels. Dev / held-out / retired paper sets.
- Live: per-paper randomised prompt versions, measured by completion and drop-off inside entered
  carousels. Dwell time is never a target.
- Rating by the owner is fine during development, never once the app is in use.

**Prompt**
- v5 and v6 are not adopted (PR #11 closed). v4 stays the locked prompt on `main` until v7, which
  is designed after the extraction spike, concept background and citations, and is locked on the
  held-out set.

**Building**
- Claude Code builds everything, backend and Android; the owner supervises through PR review and
  learns from it. PR descriptions include a short "what's new here" note explaining unfamiliar
  concepts (Kotlin, Compose, Android, infra) for the owner.

**Why:** the M0 runs (#1, #10, #13) showed principles alone don't make Sonnet teach. Context and
grounding were the missing pieces, and the original plan carried avoidable cost, ops and
rating-chore risks.
**Replaces:** the 2026-12-03 entries for the ranker location, hooks for the top 100, the VPS stack
and the budget lines, where they conflict.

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
