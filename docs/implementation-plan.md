# Implementation plan

The engineer's plan for building M1–M4. The product channel reviews it against `requirements.md`.
Labels: **measured** = from a run in this repo; **estimated** = calculated, not yet run;
**verified** = checked against the provider's current docs on 2026-12-06. Code-level choices are
recorded here; product decisions are in `DECISIONS.md` and the **Decisions and open questions**
section below.

Sections 1–13 are the plan (#5). The stage sections after them (card stage, ingestion, extraction,
repo tooling) came from V7, S4, S1 and #29, and give the detail behind the backend modules.

---

## Summary

| Milestone | What ships | Done when | Open questions |
|---|---|---|---|
| **M1a** Nightly job | Private job repo; nightly runs produce card bundles in private storage. Ingestion for the active fields only (section 13) → junk filter → expert and proven picks → extraction → context → cards → checks → gate. Pacer, run log, failure alerts | 7 nights in a row with bundles; spend within the paced budget; zero card text in logs; contract test green; Actions minutes on track for ≤ 1,500 a month | – (Q1, Q2 decided) |
| **M1b** Bare feed | APK: one-time set-up, sync, vertical feed of 5-slide carousels, plain LaTeX, tap a sentence for its source, gestures recorded and synced, backup and restore | A week of daily syncs on test bundles with no errors; restore onto a second device loses nothing | – |
| **M1c** Real cards on the phone | #38 claims-vs-evidence check in the gate. Until it ships, real cards go to a review folder, not the feed | #38's eval passes; real bundles flow to the phone | #38 (open) |
| **M2** Full app | Explore, Saved and collections, daily marker, end-of-feed line, offline cache and prefetch, concept tracker on the phone, concept state feeding the writer, status screen | Concept statuses change on reached slides; the writer gets full / reminder / skip; app works offline | – |
| **M3** Ranking | Affinity, rotation of field, type and source, exploration slots, decay, spacing, why-picked; knowledge map; live card-quality A/B; embeddings (S2); proven picks at full strength (S5) | Ranker unit tests; A/B metrics in the run log; near-duplicate merge measured | S2, S5 |
| **M4** Polish | Gesture tuning, figure handling, maths rendering (S3), faithfulness edge cases | S3 decision applied; gesture thresholds tuned from usage | S3 |

Running cost **(estimated from measured unit costs and measured volumes, section 7):** about
8.5–11 kept cards a day within the $25 cap until S5 switches on the day-0 judge, and about 7.5–10.7
after. The range depends on triage spend and whether checks run as batches. The focus fields cut
triage volume (section 13), which brings this back close to the 8.4–11 in `requirements.md` §10
(Q4: §10 is updated once S5 and #38 have measured their costs).

---

## 1. Backend layout

One Python package, `backend/frontier_feed/`, one module per pipeline stage (`requirements.md`
§8). It already holds the S4 and V7 modules (stage sections below); M1 adds the rest.

| Step (§8) | Module | Status |
|---|---|---|
| 1 Pull candidates, retractions | `ingest/` (arxiv, openalex, feeds, community, crossref, semantic_scholar) | Built in S4 |
| 2 Merge | `merge.py` (exact keys; embeddings in M3) | Built in S4 |
| 3 Signals, criticism | `signals.py` (commentary → paper links, LLM fallback; criticism classes) | M1 |
| 4 Free filters | `filters.py` (+ `groups.py`: active-field group from metadata, section 13) | Built in S4; groups M1 |
| 5 Junk filter | `triage.py` (short junk-filter prompt; no related papers, #33) | Built in S4; prompt shortened in M1 |
| 6 Day-0 judge | `judge_day0.py` (short-list per group, authors hidden, k judgements, within-group pairwise) | M1, **off** until S5 sets it up; expert picks qualify meanwhile |
| 7 Watch list | `watchlist.py` (store survivors, nightly refresh from free metadata, proven bar, expiry) | M1: collects from day one; bars from S5 |
| 8 Prior score | `prior.py` | Built in S4 |
| 9 Extraction | `cards/extract.py`, `cards/pdf.py`, `cards/fulltext.py` (order; JATS via Europe PMC) | Built in S1/V7; JATS and the night order in #57 |
| 10 Context | `cards/context.py`, `cards/concept_state.py` | Built in V7 |
| 11 Cards | `cards/documents.py`, `cards/parse.py`, `pacer.py` (how many); `cards/stage.py`, `cards/pipeline.py`, `cards/rounds.py` (the night) | Built in V7; pacer #56; night stage #57 |
| 12 Faithfulness and gate | `cards/checks.py`; `cards/claims.py` (#38, wired in through `pipeline.ClaimsCheck`) | Built in V7; hook built in #57; claims check built and wired into the night's rounds in #38 (eval pending) |
| 13 Classics | `classics.py` (weekly) | M2 |
| 14 Profile update, run log | `profile.py`, `runlog.py` | M1; run log built in #56 |
| Output | `bundle.py` (card JSON, section 3), `storage.py` (section 4), `jobstate.py` | M1 |

**Source adapters.** Every source implements one small interface: `fetch(window) -> list[Candidate]`.
A failing source is logged (counts and the error class, never content) and skipped; it never fails
the run. Per-host politeness lives in the shared `http.py` client (built in S4).

**Batch flow: submit, poll, resume.** A Message Batch takes up to 24 hours and usually under one
**(verified)**, so no run waits for one. The night is a state machine kept in a job-state file in
private storage:

```
submit run (evening)  : ingest → merge → signals → filters → watch-list refresh → submit triage batch
collect runs (hourly) : for each stage whose batch has ended → read results → do the CPU work →
                        submit the next stage's batch
rounds (one batch each, in order):
  1 triage (junk filter)
  2 day-0 judge, from S5: k judgements + within-group pairwise in one batch
  3 cards (Sonnet). Before it, in the run: pacer, extraction, concept picks (Haiku, sync: $0.0012 a paper)
  4 checks + gate together: span check, uncited-sentence attach, Opus hook check, Haiku "understood",
    #38 claims check. The gate runs even when faithfulness fails (V7), so nothing here waits on
    anything else. After it, in the run: the uncited rule applied, the trim (rare, sync),
    outcomes, publish of the passing cards
  5 rewrites of failing cards
  6 checks + gate for the rewrites, then publish
```

- **Five or six rounds a night.** Most batches finish within an hour (verified), so the chain
  fits hourly collect runs in a ~9-hour window. A collect run that finds a batch still running
  polls in-process for up to 5 minutes before exiting.
- **Job state is kept per night.** If a night's chain is still open when the next evening's
  submit run starts, the new night starts anyway. The old one publishes what has passed at its
  deadline and closes.

- Every request has a `custom_id` (already hashed to fit the 64-character limit, S4). Results are
  keyed by it, never by position. A missing or `expired` result is resubmitted once.
- Each run loads the state, advances what it can and saves it. A crashed run is simply picked up by
  the next one. Actions `concurrency:` only keeps runs of the same workflow apart: submit and
  collect have separate groups and can overlap. So the night file is saved with a conditional put,
  batch submission is idempotent (the triage claim) and the arXiv harvest holds a per-night lease.
- **Morning deadline** (private config): whatever has passed the gate by then is published, and the
  rest waits for the next night.
- **Checks as batch or sync:** checks run behind one interface with `cards.checks_mode: batch | sync`.
  Default is batch, because cost is the binding constraint (V7: $0.059 vs $0.071 per kept card,
  estimated vs measured). Near the deadline, rounds 4 and 6 run sync.

**Budget pacer** (`pacer.py`, DECISIONS 2026-12-06, `requirements.md` §10):
- Tonight's budget = (cap − spent this month) ÷ nights left, at most `budget.night_ceiling` × the
  even share (starting 3×).
- **Fixed costs first:** triage, the day-0 judge and checks for cards already in flight.
- **Cards** = min(what the rest pays for at the running cost per kept card, the demand rule).
  Demand rule: at cold start, as many as the budget allows; once there is usage, items reached per
  day recently × `cards.margin` (1.5×).
- **Spend is measured from token usage** in each batch result, times the prices in config. A
  monthly ledger in job state is the source of truth.
- The Anthropic console limit is set to the same cap as a backstop.
- When the cap limits cards: a feed notice in the status file and an issue in the private job
  repo (section 9). The `needs-decision` label is applied there.

**Run log** (`runlog.py`): one JSON record per night with:
- counts per stage, failures by class, tokens and cost per model and stage;
- the nominating signal per shipped item, plus pacer inputs and outputs.

It is written to the private job bucket and summarised in the Actions log as **counts only**. A
logging helper refuses free text from card, profile or gesture objects (tested).

**Built in #56 (pacer, run log, alerts):**
- `pacer.plan_night(today, spent, cfg, reached=…, cost_per_card_usd=…, tonight_fixed_usd=…)` is a
  pure function for the cards stage (#57):
  - It sets aside `budget.fixed_per_night_usd` (or the ledger's measured fixed spend per night, from
    3 nights) for every night after tonight, plus tonight's unbooked fixed work.
  - Even share = the rest ÷ nights left (tonight included), so a light night's budget carries over.
  - Allowance = min(the rest, `budget.night_ceiling` × the month's plain daily share). The plain
    daily share is (cap − fixed for the month) ÷ days in the month. The ceiling is anchored to it,
    not to the even share: on the last night the even share is the whole remainder, and the
    #73 review measured 211 cards on 31 Dec with $10 spent.
  - Cards = min(allowance ÷ cost per kept card, ⌈reached per day × `cards.margin`⌉).
  - Cold start (no usage yet): the even share's worth, at most the plain daily share's worth.
    Budget not needed is not spent; an underspent month ends with money left.
  - `cap_limited` when demand wants more than the allowance pays for (`limited_by`: `ceiling` or
    `month`). The cards stage records the plan on its stage (`pacer.record`).
- `runlog.py`, two layers:
  - **`safe()`** lets only numbers, booleans and identifier-like strings (no spaces, ≤ 64
    characters) into the run log and its Actions-log summary. Values under content keys
    (`headline`, `slides`, `text`, `profile`, `gestures`, …) are always redacted.
  - **`Guard`** filters `sys.stdout` and `sys.stderr` for the run: prints, logging's default
    handler and the job's own error output. A line is replaced when it holds registered content:
    - for long text, any run of 4 words in a row;
    - for values under 4 words, the whole value (a one-word value as a whole token: "robotics"
      matches, "kept:robotics" doesn't);
    - content split across two consecutive lines (both are replaced).

    The job registers the reader profile at start, if the file is present. The cards stage
    registers cards (`runlog.protect`) and M1b registers gestures when it reads them.
    **Limits:**
    - it only knows registered content;
    - it misses fragments under 4 words of a long text, paraphrases, and content split over a flush
      or over more than two lines;
    - output written straight to the file descriptors (a child process, C code) bypasses it.

    It's a backstop, not a licence to print content.
- Each run's run-log entry gains `nights`: one record per night that closed in that run.
  - A record holds the status, failures and error class per stage, and its counts (cost, and
    tokens from triage and the judge).
  - The Actions log prints one counts-only line per closed night.

**Built in #57 (cards in the night):**
- **V7 code by replay** (`cards/rounds.py`, `cards/pipeline.py`). The night may only use Message
  Batches, and the V7 checks call `ask()` synchronously. Each paper keeps a cache of answers by
  request. A pass runs V7's functions in V7's order (`pick_concepts`, `background_for`,
  `card_params`, `span_check`, `uncited_rule`, `trim_slides`, `gate`, `outcome`, `rewrite_turns`).
  An unanswered call is recorded and a placeholder of the schema's shape is returned. Each step whose
  input depends on an earlier one waits behind a barrier. All papers' unanswered calls go into
  one batch: a **round**. A test checks the night writes the same card as V7's synchronous order and
  pays for no request V7 wouldn't make. The one exception is documented: a concept's parent article
  is matched in the same round as its own (≈ $0.00003).
- **Rounds per card:**
  - **5** when it passes first time: concepts, background, card, checks, gate.
  - **+2** for a trim (the trim, then the re-check of the trimmed sentences).
  - **+3** for a rewrite (card, checks, gate).

  **Concept picks are batched too.** The plan above had them sync, but #55 put the night on
  batches only. A run polls its batch in-process within `cards.night.run_budget_minutes`, so several
  rounds usually finish in one run. A run polls only when the batch can be expected to end within
  its budget (tonight's measured median round time, else `round_minutes_estimate`).
  `cards.night.max_rounds` (16) bounds a check that keeps failing. Actions minutes, estimated:
  worst case ≈ 24–56 extra a night (3–7 runs × 8 minutes); typical ≈ 8–16.
- **How many:** the pacer's cards ÷ `expected_keep_rate` (0.8, V7 held-out) papers are started.
  The cost per kept card comes from the config until `running_cost_min_kept` cards are kept that
  month, then from the ledger (`cards_kept` per night, card spend). Once a round's measured spend
  passes tonight's allowance, no new card call goes out: those papers stop with `budget_stop`.
- **Which picks:** in this order:
  1. carried papers;
  2. picks waiting from earlier nights (≤ `pick_wait_nights`);
  3. tonight's picks (fresh first, then by judge score).

  Picks are rotated over the groups by their shares. A paper never gets a second card
  (`cards/carded.json`).
- **Text:** OpenAlex single lookup (free: authors, abstract, PMCID, open-access PDF). Then, in order:
  1. arXiv HTML;
  2. LaTeX source;
  3. **JATS** from Europe PMC (`/<PMCID>/fullTextXML`, `extract.x_jats`);
  4. pypdf (`cards/pdf.py`, moved from `eval/cards_eval.py`);
  5. the abstract.

  A paper with neither text nor abstract is skipped and counted.
- **Commentary text is not fetched yet** (#84, needs-decision). The expert outlet and its link go
  on the card (`expert_coverage`), but V7's commentary *document* needs the article's text, and
  nature.com serves a bot-check page to the runners (#83).
- **Safety and accounting:**
  - **Limits:** downloads are capped (`fetch_limits`); pypdf reads at most `pdf_max_pages` pages
    and stops between pages past the time budget.
  - **Reader profile:** counted as `profile:local|example`; the example profile raises an alert
    once a night.
  - **Spend:** an answer's spend is booked even when its paper is gone.
  - **Carried papers:** they wait while their cancelled batch is still running, and a carried
    paper already carded is dropped.
  - **Carded:** papers are marked carded only after the bundle is written (`mark_published`).
  - **No picks:** a night with nothing to write (no pick tonight, none waiting, nothing carried)
    gets a status note, not an alert. Picks the pacer didn't start still alert.
  - **Claims at publish:** a claimed round with no id that the API doesn't list yet, and that is
    younger than `CLAIM_GRACE`, is kept as an orphan. The next night adopts and cancels it, or
    drops it once old.
  - **pypdf floor:** `>=7.4.1`. The advisories to 10 Nov 2026 are fixed by 7.0.1.
- **Publish** (`finalize`, from the final stage, also at the deadline):
  1. reads an ended round; a running round is cancelled, and its spend and answers are collected
     the next night;
  2. runs a last pass with `at_publish=True`;
  3. validates each card on its own (an invalid card is dropped and counted; the rest publish);
  4. publishes to `review/bundles/` in the cards bucket (`cards.night.publish_prefix`) until #38
     ships;
  5. carries what isn't finished: `held` (#38), `budget_stop`, `deadline`. Carried papers keep
     their paid answers, for up to `carry_max_nights`.
- **#38 hook:** `pipeline.ClaimsCheck`, run on a card that passed the gate. It returns keep /
  downgrade / drop / retry / held, or `None` while it waits on its own call. A check still
  unanswered at publish is held, never shipped unchecked. The night's is `claims.Check` (below;
  `claims.enabled: false` gives `NoClaims`, for tests only).
- **Bundle order:** prior score, highest first (`stage.bundle_order`). The phone ranks a group's
  cards by bundle order before prior score, so the claims downgrade and the abstract-only penalty
  rank a card lower here.
- **State:** all in the private job bucket:
  - `nights/<night>/cards.json`: papers, inputs, cached answers and the round, claimed before
    sending, adopted like triage's (`night.find_batch`);
  - `cards/carry.json`;
  - `cards/carded.json`.

  Stage counts are numbers only. Built cards and titles are registered with the run-log guard.

---

## 2. Private job repo

**Built in #53:**
- `storage.py`: R2 over the S3 API, plus folder and in-memory versions, with conditional puts and
  an R2 usage meter.
- `jobstate.py`: nights and the ledger as JSON files, not SQLite. They're small, readable, and
  written with conditional puts.
- `job.py`: the `submit`, `collect` and `watchdog` runs.
- `alerts.py`: issues in the private repo.
- `deploy/job-repo/`: the workflow templates, and the owner's set-up steps in its README.
- `scripts/bump_job_ref.sh` isn't built yet: bumping `job-ref` is a one-line edit until it's
  needed.
- **Dry-run night on real R2 and Actions (measured, 2026-12-07).** One submit and two collect runs,
  started by hand about 20 minutes apart, closed the night (complete) and published an empty
  bundle. A watchdog run then read the publish back from R2. Details are on PR #62.
  - **Minutes:** each run took 22–29 seconds, counted as 1 minute.
  - **R2:** 5–10 Class A and 10–12 Class B operations per run.
  - **Checksums:** boto3 1.44's default request checksums work with R2, so no
    `R2_CHECKSUMS=when_required` fallback is needed.

**Built in #54 (focus fields, ingestion, junk filter):**
- `groups.py`: a paper's group from its arXiv categories and OpenAlex topics, with the precedence
  from section 13; everything matching no active group is dropped before any model call. Config
  `fields.active` replaces the hand-written field list, its arXiv map and "Other" (S4's copy is
  frozen in `backend/spikes/s4_legacy_fields.yaml`).
- `ingest/openalex.py`: topics for arXiv papers by DOI (100 per list call); the group lanes and
  medRxiv/bioRxiv (#50) as one OpenAlex filter each.
- `junk.py` and `prompts/junk_v1.txt`: the junk filter, with the group's scope check.
- `night.py`: the real `triage` stage on #53's stage machine. Submission is claimed before sending
  (create-only put), so a lost save can't send a night twice; a stage may now answer `WAIT` (it
  stays pending until the next run). Real nights run triage, then a placeholder cards stage until
  #57, then publish an empty bundle. The workflows still run `--dry-run`.
- `cards/evidence.py`: medRxiv and bioRxiv mint their own DOIs; a repository source now means
  preprint (it was tagged peer-reviewed).
- **The nightly windows (measured 2026-12-07):** OpenAlex's created-date filter needs a paid plan
  (HTTP 403), so the journal lane and preprints use a 14-day publication-date look-back and the
  seen list stops repeats. arXiv: the last 3 OAI datestamp days (a missed night is caught up),
  papers still at v1 only. A paper counts as seen once it has a verdict, so failed requests retry.
- **arXiv OAI resilience (#78; the 17 Dec night failed on a 503 storm from oaipmh.arxiv.org).**
  - `http.py` has per-host retry policies (`RetryPolicy`). arXiv OAI: 6 retries, backoff 10 s
    doubling to 120 s, `Retry-After` honoured (seconds or a date, capped at 300 s), still one request
    every 3.1 s on one connection (help/api/tou, re-checked 2026-12-17). Config: `arxiv_oai`.
  - The harvest is resumable (`arxiv.harvest_units`). Each (set, datestamp day) is one unit with
    from=until=that day. After every page, its records and its resumptionToken (with the day it was
    issued) are saved under `nights/<night>/arxiv/`. A later run continues from the token. A token
    from an earlier day is treated as expired (help/oa: tokens "expire daily"), and so is an OAI
    `badResumptionToken`; either way that unit restarts.
  - Each run harvests for at most `run_budget_minutes` (10), and no retry sleeps past that. A
    stage with units still open WAITs (it doesn't fail), and the next collect resumes.
  - A unit is given up after `max_unit_failed_runs` (4) failing runs, or when it is still open
    `give_up_hours_before_deadline` (3) before the night's deadline. The night then goes on with the
    other sets and sources. The run log gets `source arxiv:<set> failed (<error>)` and the counts
    get `source_failed:arxiv:<set>`. An alert issue `Source failed: arXiv (<night>)` is opened.
  - Errors are logged as `http.describe()`: class, status and host, e.g.
    `HttpError:503@oaipmh.arxiv.org`, never URL params. This goes in the failure line, the
    alert body and the night's `last_error`.
  - `job.stage_max_failures: {triage: 5}` (other stages 3): an OpenAlex outage still raises, but
    the night's deadline bounds it anyway.
  - Hardening after #78's review:
    - A 200 whose body isn't XML (an HTML error page, a cut-off body) counts a failed run, logged as
      `ParseError`, like a 503.
    - A resumption token that fails `token_max_failed_runs` (2) runs in a row, or gets a 4xx other
      than 429, is dropped. The next run restarts that unit's day. 2, not 1, so a one-off 503 on a
      token page still resumes from the token.
    - One harvest per night: `nights/<night>/arxiv/lease.json` holds the owner run id
      (`GITHUB_RUN_ID`) and an expiry, `lease_minutes` (20) after the harvest starts. It is created
      with If-None-Match, taken over (when expired) and released with If-Match on the etag read. A
      run that finds another run's live lease WAITs; a crashed run's lease frees itself.
    - If the deadline skips triage while units are still open, the open units (and any the harvest
      never reached, `not_reached`) are given up. The night records `source_failed:arxiv:<set>` and
      opens `Source failed: arXiv (<night>)`, so it isn't only "no cards". Hook: a stage's optional
      `skip()`, called by `jobstate` when the deadline skips it.
    - HttpError messages name host and path only (no params, so no resumptionToken). httpx's own
      logger is pinned to WARNING, because at INFO it prints every full URL, params included.
    - Tests run with pytest-timeout (60 s each), so a loop regression fails instead of hanging.

**Built in #55 (curated lane, watch list, day-0 judge):**
- `curated.py`: the curated lane, moved from S4. Feeds (`sources`), HF Daily Papers and HN for
  the last `curated.window_days` (2) become signals on the papers they link to. Missing papers
  are looked up (arXiv, OpenAlex by DOI) and grouped like the firehose. Then they go through the
  same screen and junk filter. A paper already judged on an earlier night isn't sent again; its
  new signals go to `nights/<night>/signals.json` for the watch list.
  - Journal News & Views (`kind: openalex_commentary`, `ingest/commentary.py`, decision
    2026-12-17): the job never loads nature.com pages (they serve GitHub's runners a bot-check
    page). One OpenAlex list call per source: the journal's `primary_location.source.id`,
    `type:other`, publication dates from `curated.lookback_days` (21) before the window to its end
    (OpenAlex can date a piece to its issue and indexes a day or more late), and the journal's DOI
    prefix. Then one `cited_by:<W id>` call per item: the companion paper is the newest reference
    no older than `curated.companion_max_age_days` (120); one ref per item (`max_refs: 1`). Only
    when OpenAlex lists no references for the item (`referenced_works_count` 0) or the `cited_by`
    call fails does it fall back to Crossref's reference list, dated with one OpenAlex `doi:a|b|...`
    call and held to the same newest-within-120-days rule. References that exist but are all too old
    mean no companion, with no fallback. The item URL is its doi.org link. `curated.no_fetch_hosts`
    (nature.com) and doi.org links under `curated.no_fetch_doi_prefixes` (10.1038/) are never
    fetched: not as feed URLs, article pages, or redirect targets (`Http.request(refuse=...)`
    follows redirects by hand and checks each one). This replaces the `nature_archive` HTML adapter
    (#74), which is removed.
  - A source that can't be read is an error, not a quiet week (first Dev run, 17 Dec): a first
    request that fails, an RSS URL that answers with a non-feed page, an OpenAlex call that fails.
    Each is counted as `source_error:<name>:<why>`; refused article pages as
    `page_fetch_failed:<name>:<why>`. Every enabled source gets `feed_items:<name>` and
    `feed_linked:<name>`, zeros included.
  - `enabled: false` switches a source off (reason in a config comment).
  - Silent sources: `curated.source_health` (in the triage stage) keeps, per enabled source, the
    nights in a row with no usable items (`curated/source_health.json` in the job bucket). Silent
    means no items, or items of which none linked a paper while fetches failed. At
    `zero_alert_nights` (per source, default `curated.zero_alert_nights`) it opens a
    "Curated source silent: <name>" alert; items coming back close it (only a streak that had
    reached the limit closes the alert). Counted once per night, except that a night counted
    silent turns healthy if a later run that night gets items. A night where the curated lane
    failed (`curated_failed:*`) or a source has no `feed_items:<name>` count is not measured and
    leaves the streak unchanged. OpenAlex N&V sources alert after 10 (NM) and 14 (NMI) nights: the
    21-day look-back already absorbs their quiet spells.
  - An item never counts its own id as a paper ref (`extract_refs` drops the page's own DOI or
    arXiv id; the Crossref path drops the item's own DOI). Matters for Nature Medicine and Nature
    Machine Intelligence N&V, whose own DOIs look like article DOIs (s41591, s42256).
- `watchlist.py`, a stage after triage:
  - Every survivor joins the list for its group's window (`watchlist.default_window_days`,
    120 until S5).
  - Each night it attaches signals, expires old rows and refreshes due rows from free metadata:
    - OpenAlex (100 per call): the cited-by count kept as a series; journal or conference
      acceptance; retraction.
    - Semantic Scholar batch (500 per call): influential citations.
    - Crossref weekly: criticism.
    - Hugging Face weekly, capped at 300 a night: models, datasets and Spaces that link the paper.
  - Rows younger than 30 days refresh nightly, older ones every third night. A row a source
    doesn't know is dated too, so it isn't asked again every night.
  - Hugging Face's nightly cap goes to rows never checked (newest first), then to the longest
    unchecked.
  - A source failing 3 calls in a row is skipped for the rest of the night, so an outage costs
    minutes, not the night.
  - Only shards whose content changed are rewritten.
  - Picks go to `nights/<night>/picks.json`:
    - **expert** picks (`filters.nominated`: at least one tier 1–4 source; community sources never
      nominate, however many, PR #65 review) are fresh picks,
      made once;
    - **proven** picks only when a bar is in config (none until S5), so the list only collects.
- **Criticism from free metadata:**
  - Retraction, withdrawal or removal (Crossref), or OpenAlex `is_retracted` → the row leaves the
    list for good and its key goes to `watchlist/retracted.json`.
  - Expression of concern or partial retraction → disputed.
  - A published comment or reply (Crossref `has-comment` / `has-reply`) → contested.
  - Correction → caveat.

  A row is never downgraded. Reading
  commentary *text* for criticism needs a model and is left to the card-stage claims check (#38).
- `judge_day0.py`, with the draft prompt `prompts/judge_day0_v0.txt`:
  - It's a stage after triage that runs only when `judge_day0.enabled` is true and a bar is set,
    so it's off now.
  - The short-list per group puts papers with any signal first, then a seeded shuffle (a
    placeholder for S5).
  - Requests carry the title, source and abstract only (no authors). Each paper gets k scores,
    and the top of the short-list is compared in pairs, both orders, in one batch.
- **Measured 2026-12-07 (live, no model calls):**
  - The refresher returned cited-by counts, acceptance, influential citations, Crossref relations
    and HF reuse for three known papers in 7 s.
  - Two days of feeds and community gave 3 linked signals (2 feed items unlinked).
  - A known retracted paper was flagged by OpenAlex (`is_retracted` in a DOI-filtered list call;
    S4's note that lists drop retracted works was wrong) and by Crossref.
  - Made-up ids came back as misses from OpenAlex and Semantic Scholar, and as zero reuse (HTTP 404)
    from Hugging Face.

**Scheduler (DECISIONS 2026-12-16, built in `scheduler/`).** A Cloudflare Worker's Cron
Triggers start the private workflows through `workflow_dispatch`, because GitHub's own cron started
runs 11–16 hours late (measured, #55).
- The Worker maps each cron to a workflow file through config (`JOBS`). Its token is
  fine-grained, on the job repo only, with *Actions: read and write*. Crons, the repo name and the
  token live only in Cloudflare or in a gitignored `scheduler/wrangler.toml`.
- It sends the cron as the `schedule` input. The three workflow templates in
  `deploy/job-repo/.github/workflows/` define that input and pass it on as `FF_SCHEDULE`, so the
  late-start check keeps working.
- Anything but a 2xx answer fails the invocation (5xx, 429, network errors and 20 s timeouts are
  retried twice). The handler awaits the retries, so the invocation stays alive through them.
- GitHub's cron is removed from submit and collect once the Worker is verified. It stays on the
  watchdog as an independent fallback.
- Free plan: 5 Cron Triggers per account; this uses 3 (verified, Cloudflare Workers limits,
  2026-12-16). Cost: $0. Owner set-up: `scheduler/README.md`.

| Public (this repo) | Private (job repo) |
|---|---|
| All code, prompts, `config/pipeline.yaml`, example configs, tests | `.github/workflows/nightly.yml` (submit and collect crons) |
| CI on PRs (free for public repos, verified) | `config/reader_profile.local.yaml` and other `*.local.*` files |
| | Run logs and alert issues |
| | GitHub Secrets: Anthropic, OpenAlex and Semantic Scholar keys; the job's storage credential |

- **The job checks out this repo at a pinned commit** (`ref:` in the private workflow). The owner
  bumps it by merging a one-line PR in the private repo, so a bad merge on `main` never breaks the
  night. `scripts/bump_job_ref.sh` prepares that PR.
- **Secrets flow:** GitHub Secrets → environment variables of the run → read by the code. They
  never go into files, logs or the bundle. `http.py` already redacts keys from error text (S4).
- **Workflow permissions:** `contents: read`, plus `issues: write` for failure alerts. Nothing else.
- **No data in Actions artifacts or caches.** Job state lives in private object storage.

**Actions minutes (private repos).**

Facts **(verified, GitHub docs, 2026-12-06)**:
- Included per month: GitHub Free **$12**, GitHub Pro **$18** of compute, at **$0.006 a minute**
  for a 2-core Linux runner. That's about 2,000 and 3,000 minutes (my calculation).
- "If your account does not have a valid payment method on file, usage is blocked once you consume
  the included compute usage."
- A job may run up to **6 hours**.

**Budget (decided on #48): ≤ ~1,500 minutes a month.** That's inside Free's included amount with
headroom. No payment method goes on the GitHub account, so runs can never bill: the worst case is
blocked runs, which the alerts catch (section 9).

| Run | Each | Per month (estimated) |
|---|---|---|
| Submit run: ingestion for the active fields, merge, filters, watch-list refresh | 12–18 min | 360–540 |
| Collect runs: 7 a night (hourly from submit to the morning deadline), ≤ 2 min of in-process polling | 1–3 min | 210–630 |
| Watchdog run, mid-morning | ~1 min | 30 |
| Classics (weekly) | ~10 min | 40 |
| **Total** | | **≈ 640–1,240** |

- The design keeps the night at **≤ 50 minutes**. A collect run polls for at most 2 minutes (was
  5); the chain has 5–6 rounds, so 7 collect runs leave a spare round for a slow batch.
- **Measurement:** every run records its own duration, rounded up to the minute, in the run log.
  The monthly total and the projection for the month go in `status.json` and the run log.
  (GitHub's per-run timing API is closing down, verified, so the job doesn't rely on it.)
- **Alert:** when the month's projection passes 1,300 minutes, the job opens an issue (section 9).
- **If it runs high,** in this order: cut in-process polling first, then collect runs every
  2 hours after the third round.

---

## 3. Card JSON schema (built in #52)

One card is one JSON object. A nightly **bundle** is `{schema_version, run_date, cards: [...]}`.
Field names are final. Built in #52:
- `schemas/card.schema.json` (JSON Schema 2020-12; the root is the bundle).
- `backend/frontier_feed/bundle.py`: `build_card` turns the V7 card stage's output into a card;
  `check_bundle` runs the schema plus the checks it can't express.
- `backend/tests/test_bundle.py`: the contract test.
- `schemas/examples/bundle.example.json`: the phone's fixture, synthetic text only, generated by
  `python -m frontier_feed.bundle_example`. A test fails if it drifts from the code.

```
card
  schema_version      "1"
  id                  "c1-" + 16 hex of SHA-256 of the primary key (arXiv ID without version > DOI
                      lower-cased > OpenAlex ID)
  paper               {title, authors[≤3], et_al: bool, venue, year, arxiv_id?, doi?, openalex_id?, url}
  group, subfield     focus field (rotation group, a config value) and OpenAlex subfield (from
                      metadata, never the model)
  type                "paper" | "review" | "classic"
  lane                "fresh" | "proven"
  why_picked          {kind: "expert" | "day0_judge" | "proven" | "classic", reason: "Editors' Suggestion"}
  evidence            {level: "preprint" | "peer-reviewed", criticism: null | "caveat" | "contested" | "disputed"}
  claims_note         null | short text from #38 when claims outrun the evidence (also shipped,
                      cited, in the result slide's limits block with role "claims_note")
  claims?             {verdict: "supported" | "overstated" | "unclear", downgrade: bool,
                       limitations_stated, limitations_shown}   (#38; optional, every card after #38)
  abstract_only       bool   (labelled on the card; ranking penalty)
  prior_score         number
  created, expires    dates (expires = created + 90 days)
  figure              {url, caption} | null       (from arXiv HTML; else key_statement)
  key_statement       LaTeX string | null
  slides[5]
    kind              "hook" | "idea" | "how" | "result" | "doors"
    order             exactly hook, idea, how, result, doors
    hook only:        headline sentences[≥1], line sentences[≥1]
    idea, how, result: sentences[≥1]
    result only:      limits?: sentences[≥1]   (#38's limits block, own word cap)
    doors only:       connects[], questions[], source {text, url, expert_coverage[{outlet, url}]}
  sentence            {text, citations[≥1], support: "supported" | "partial", inherited?: bool,
                       role?: "claims_note" | "limitation"   (#38, limits block only)}
  citation            {doc_kind: "paper" | "metadata" | "commentary" | "background",
                       doc_title, doc_url, start, end, cited_text}
  concepts[]          {id: "wikipedia:<Title>" | "slug:<name>", name,
                       slide: "hook" | "idea" | "how" | "result", status_used: "full" | "reminder" | "skip"}
  topics[]            OpenAlex topic IDs
  checks              {span_supported, span_partial, uncited_attached, uncited_deleted,
                       trimmed_slides, rewritten: bool, gate_model, hook_model}
  prompt_version      "card_v7"
```

- **Limits** come from `cards.word_caps` × (1 + `cards.cap_tolerance`), rounded down, the same
  limit the trim uses. JSON Schema can only limit characters, so `check_bundle` counts the words.
  The schema has character ceilings as a backstop (600 per sentence).
- **`check_bundle` also checks:** citation spans aren't empty, `expires` is after `created`, and
  ids are unique. The job publishes a bundle only when it returns no problems (M1a-6). Its messages
  name paths and rules, never values, so they're safe for the job's log.
- **`build_card` refuses** a sentence whose checks didn't pass (only passed cards are built), drops
  repeated citations, and gives each citation the plain title the phone shows: the paper's, the
  outlet's, or the Wikipedia article's. Background citations must carry the Wikipedia link.
- **Every shipped sentence is cited** (`citations` has at least one item). The uncited-sentence rule
  has already attached slide citations or deleted the sentence, and deleted sentences are left out.
- **Measured in #52:** all 28 kept V7 cards (dev and held-out) validate. That check runs only
  locally, because the eval outputs are gitignored.
- **Concept IDs** are the Wikipedia article title of the background used, normalised (stable and
  already the cache key), else a slug of the name. The phone counts an explanation only when the
  reader reaches `slide`.
- **`cited_text` holds paper and Wikipedia passages.** It lives only in private storage and on the
  phone, never in this repo. Background citations carry `doc_title` and `doc_url`, so the source
  sheet can show the attribution Wikipedia's licence asks for.
- **Versioning:** additive changes keep `schema_version`; anything else bumps it. The app renders
  every version it knows and skips cards with a newer one (no crash).

---

## 4. Storage layout

Three **separate buckets** in Cloudflare R2 (decided on #48: Q1). Separate
buckets, because storage tokens are scoped by bucket, not by folder. Keys are paths:

```
cards/                       written by the job, read by the phone
  index.json                 list of bundles with dates and sizes
  bundles/YYYY-MM-DD.json    the night's cards
  figures/<card-id>.<ext>
  app-config.json            phone-side tunables (section 6; schemas/app-config.schema.json).
                             Written at publish next to the bundle, so under review/ until #38 ships
  status.json                last run: time, cards published, failures, cap notice
  concept-index.jsonl        card id → concept ids and the slide explaining each (kept forever)
sync/                        written by the phone, read by the job
  gestures/<device>/YYYY-MM-DD-<n>.jsonl   append-only segments
  state/<device>/latest.json               snapshot: concept state, saves, collections, ranker state
  state/<device>/YYYY-Www.json             weekly snapshots, last 8 kept
job/                         job only; the phone has no access
  nights/YYYY-MM-DD.json     per-night stage machine (built in #53)
  ledger/YYYY-MM.json        the month: R2 operations and stored bytes, Actions minutes, spend (#53)
  runlog/YYYY-MM.json        one record per run: stage events, minutes, R2 operations (#53);
                             per closed night: stage counts, cost, tokens, failures (#56)
  nights/YYYY-MM-DD/         the night's working files (#54): candidates.json (sent to the junk
                             filter), triage-claim.json (batch id, claimed before sending),
                             survivors.json (kept papers with group, item type, hype flag),
                             signals.json (new signals for papers judged earlier, #55),
                             picks.json (expert / proven / day-0 picks for the cards stage, #55),
                             judge-index.json (day-0 judge, when on)
  seen.json                  paper key → night first sent to the junk filter, kept 45 days (#54)
  (Only `nights/YYYY-MM-DD.json` are night records; reading the working files under
  `nights/<date>/` as nights broke every run of the first real nights, #55.)
  watchlist/YYYY-MM-DD.json  the watch list, one shard per entry night (#55): paper key → ids,
                             group, signals, cited-by series, influential, reuse, acceptance,
                             criticism, last checks, picked. Expired shards are deleted.
  watchlist/retracted.json   keys of papers removed for retraction (#55)
  backup/                    weekly copies of sync/ snapshots and gesture segments
```

**Retention:**
- A bundle older than 90 days is deleted by the job, except cards the reader engaged with, which
  the job copies to `cards/kept/` from the synced gestures.
- Watch-list rows expire at their group's window (S5).
- Run logs are kept for 1 year.
- Gesture segments, the latest snapshot and `concept-index.jsonl` are kept indefinitely (a few KB
  a day, estimated): they are what a restore rebuilds from.

**Expected size (estimated):** bundles ≈ 10 cards × ~15 KB ≈ 150 KB a night, ≈ 15 MB for 90
days. Job state stays under 50 MB. Figures are the largest part, ≈ 100–300 KB each. All of it fits
easily in R2's free tier: 10 GB-month of storage, 1 million Class A (writes, lists) and 10 million
Class B (reads) operations a month **(verified)**.

**R2 usage is metered, so there's no silent bill** (decided on #48):
- R2's docs say enabling it goes through a checkout flow that adds an R2 subscription, and usage
  is billed monthly **(verified)**. They don't say whether a payment method is needed on the free
  tier; it may be, so set-up assumes one.
- The job counts its own Class A and B operations and the bytes it stores. The phone counts its
  own operations and uploads the counts with its gesture segments.
- The job adds both up each night against the free limits, writes them to `status.json` and the
  run log, and alerts at **50%** of any limit (status screen and an issue, section 9).
- **Expected use (estimated):** under 1% of the operation limits and under 1 GB of storage.

**How the phone authenticates:**
- **No Anthropic key on the phone, ever.** The phone only talks to storage.
- It holds storage credentials only: read-only on `cards`, read-write on `sync`, nothing on
  `job`. They are scoped and revocable (Q2).
- The credential is entered once on a set-up screen, pasted or scanned as a QR code from the
  owner's computer. It is never built into the APK, which is published on GitHub Releases.
- On the phone it is stored encrypted with an AES key held in the Android Keystore (the key
  material can't be extracted, verified), with the ciphertext in app storage.

---

## 5. Android architecture

Kotlin, Jetpack Compose, Room, WorkManager, Coil, kotlinx.serialization (`requirements.md` §9).

| Gradle module | Holds |
|---|---|
| `:app` | Navigation, set-up screen, status screen, DI wiring |
| `:core:model` | Card schema types (generated from or tested against `card.schema.json`) |
| `:core:data` | Room database, repositories, the R2 client (S3-compatible API) |
| `:core:sync` | WorkManager workers: download bundles, upload gestures, snapshots, restore |
| `:core:ranking` | Pure Kotlin, no Android: M1 rotation and prior; M3 affinity and exploration (unit-tested) |
| `:core:concepts` | Pure Kotlin: concept state machine (new → learning → familiar, resets, decay) |
| `:ui` | Theme (design.md), the generic slide renderer, feed, Explore, Saved |

**As built in #58 (first PR).** Code-level choices; the first two bullets depart from the table above:
- The R2 client is its own pure-JVM module, `:core:r2` (a SigV4 signer on OkHttp, tested against
  signatures botocore produces via `scripts/sigv4_vectors.py`), not part of `:core:data`.
- Modules are added when their issue starts (`:ui` and `:core:ranking` in #59), never as empty
  shells.
- `:core:model` is pure JVM too: card and bundle types, `CardValidator` and the set-up code
  parser. A JVM test validates `schemas/examples/` against `schemas/card.schema.json` and checks
  that every required key and enum in the schema exists in the Kotlin types (drift test).
- Credentials: an AES-256-GCM key in the Android Keystore encrypts one small file; no
  `security-crypto` (deprecated). A lost or broken key means "re-scan", never a crash.
- DI is manual (`AppContainer` plus a `WorkerFactory`), no Hilt.
- Toolchain (verified against Google Maven, Maven Central and services.gradle.org on
  2026-12-17): AGP 9.5.3 with built-in Kotlin, KGP 2.4.21, KSP 2.3.16, Compose BOM 2026.12.00
  (needs compileSdk 37.1), Room 2.8.5, WorkManager 2.12.0, OkHttp 5.5.1, JDK 17. Pinned in
  `android/gradle/libs.versions.toml`.
- SDK levels: **minSdk 35** (one current phone, plan review on #58), targetSdk 36,
  compileSdk 37.1.
- Room 2.x, not 3.x: Room 3 targets Kotlin Multiplatform and drops SupportSQLite, which this
  one-platform app doesn't need. Moving later is mostly an import change.
- The set-up code (QR or pasted) is compact JSON with a version field, the account ID, a
  `[bucket, key id, secret]` triple per bucket and an expiry date. Bucket names travel in the
  code, so the same app points at the dev buckets (`ff-cards-dev`, `ff-sync-dev`) or the real
  ones. If the R2 token form has no hard expiry, the date is a rotation reminder.

**As built in #59 (first PR, feed part 1).** Code-level choices:
- `:core:ranking` (pure JVM) holds `FeedRanker`: smooth weighted round-robin over the groups by
  their shares, with running credits kept in `sync_state` (`rotation_credits`) so shares hold
  across days; newest bundle, then the bundle's own order (`card.position`), then prior score
  within a group. A group with no cards skips its turn; a group missing from the config gets the
  smallest share.
- Seen cards (owner's decision 3 on #59): a card is seen once its hook settles on screen; it
  stays reachable, before the opening page, until a newer bundle with cards arrives
  (`card_state.seen_bundle`), then leaves the feed. "Not interesting" and "Junk" remove it at
  once. Saved cards stay on the phone for Saved (M2) but leave the feed like any other.
- `GestureTracker` (pure, in `:core:model`) turns pager settles into events; `left` has a
  `detail` (`background`, `dismissed`, `end`) when it isn't a swipe, and only swipes get `quick`.
  Going to the background closes the visit, so a killed app loses nothing.
- Room version 2 (auto-migration, no spec): `card.position`, `card_state`, `gesture`. Each
  gesture is written at once, on one background thread so writes keep their order.
- `:ui`: one generic renderer; each slide body is one `BasicText` with
  `TextAutoSize.StepBased` set to exactly two sizes. Maths goes through a `MathRenderer`
  interface (spike S3 on #4); M1's `MonospaceLatex` draws `$...$` as raw LaTeX in an
  `InlineTextContent` so each sentence stays one tap target. Only extractor-shaped `$` pairs
  count as maths, so prices stay text. Fonts are bundled (OFL), not downloadable.
- Still to come in #59: the gesture schema and upload to `ff-sync`, `app-config.json` (job side
  and phone side), figure download, expiry clean-up in the sync worker.

**Room schema (M1, grows in M2):**

| Table | Columns |
|---|---|
| `card` | id PK, json (the card), group, lane, prior, created, expires, bundle_date, abstract_only |
| `card_state` | card_id, first_seen, seen_bundle, last_slide_reached, finished, saved, dismissed |
| `gesture` | id, card_id, kind, slide, at, tz_offset_min, duration_ms, quick, detail, sentence, prompt_version, synced |
| `concept` | id, name, status, full_count, reminder_count, last_seen, resets (M2) |
| `collection`, `saved_item` | Saved and collections (M2) |
| `ranker_state` | key, json (M3: affinities, rotation position) |
| `sync_state` | last bundle, last uploaded gesture id, last snapshot |

**Sync with WorkManager:**
- A periodic worker runs every few hours; the minimum interval is 15 minutes (verified). It needs
  a network connection and is retried with backoff.
- It downloads new bundles from `cards/index.json` and uploads unsynced gesture segments.
- A one-time expedited sync also runs when the app opens, and an upload when it goes to the
  background.

**Generic slide renderer:**
- Renders any `slides[]` from the schema with no per-content code, so card changes never need an
  app update.
- Nothing scrolls inside a slide: text size steps down once if needed, and the tolerance in the
  schema keeps that rare. M1 measures on-phone fit and logs slides that needed the step-down.
- LaTeX is shown as plain text in M1 (S3 in M4).
- Tapping a sentence opens a bottom sheet with its `cited_text` and the source at once (no
  double-tap gesture, so no double-tap delay; #59).

**Gesture capture:** from page changes of `VerticalPager` and the per-card `HorizontalPager`, with
timestamps; the long-press sheet; save; open paper; share to Claude (title and link only, #59).
- Quick swipe-away is "left the hook within `quick_swipe_s` (2 s)".
- Dwell time is recorded only to apply that threshold. It is never a ranking or quality target
  (§6).

**Ranking:**
- **M1:** prior score + rotation over groups from `app-config.json` + 90-day expiry. Unseen cards
  are served best first.
- **M3:** per-subfield affinity (half-life config), rotation of field, type and source,
  exploration share, empty-field fallback, spacing, why-picked.
- All of it is in `:core:ranking`, with unit tests for rotation and expiry (CLAUDE.md, Testing).

**Concept tracker (M2):**
- Counts an explanation when `last_slide_reached ≥ concept.slide`.
- Moves concept status by the config thresholds, and drops a concept back one step after the
  unseen gap.
- "Explain this again" → new; "Already know this" → familiar.
- The state syncs in the snapshot. The job reads it into `concept_state` (built in V7) and the
  per-field summary.

**Distribution:** a signed APK on GitHub Releases, built by a release workflow that runs on version
tags only. The signing key is in GitHub Secrets and never reachable from PR builds. The public APK
holds no secret.

---

## 6. Config: where tunables live

- **Job side:** `config/pipeline.yaml` (public, generic) plus private `*.local.*` files in the job
  repo. Read by `config.py` (built in S4); every value has its reason and what tunes it.
- **Phone side:** an `app:` section of `pipeline.yaml`, written by the job to `cards/app-config.json`
  each night, so phone tunables change without a new APK. The phone falls back to built-in defaults.
  Built (#59, `backend/frontier_feed/app_config.py`): the file holds the active groups (key, name,
  share, colour, text colour from `fields.active`) and the `app` sections below; its contract is
  `schemas/app-config.schema.json` with the example `schemas/examples/app-config.example.json`
  (regenerate with `python -m frontier_feed.app_config`). It's written at publish next to the
  night's bundle (`cards.night.publish_prefix`). The `app.concepts` and `app.ranking` keys come in M2/M3.

| Tunable (architecture brief) | Key | Read by |
|---|---|---|
| Full explanations before learning (~3) | `app.concepts.full_to_learning` | phone |
| Reminders before familiar (~3) | `app.concepts.reminders_to_familiar` | phone |
| Unseen gap before a concept drops back | `app.concepts.decay_days` | phone |
| Concepts per card | `cards.max_concepts` | job (exists) |
| Active fields and their shares | `fields.active.<group>.share` (+ `fields.paused`) | job (what's fetched) and phone (rotation) |
| Exploration share (~20%, inside active fields) | `app.ranking.exploration_share` | phone |
| Firehose share (~25%) | `selection.firehose_share` | job |
| Classics and reviews (~1 in 15) | `app.ranking.classics_every` | phone |
| Interest half-life | `app.ranking.half_life_days` | phone |
| Quick swipe-away (~2 s) | `app.gestures.quick_swipe_s` | phone |
| Unseen item expiry (~90 days) | `app.retention.unseen_days` (+ job deletion) | both |
| How long a seen card stays in the feed (until the next bundle) | `app.retention.seen_until` | phone |
| Largest figure downloaded per card (2 MB) | `app.figures.max_bytes` | phone |
| Field colour and text shade per active group | `fields.active.<group>.{color, text_color}` | phone |
| Card margin over recent reading (1.5×) | `cards.margin` | job |
| Word-cap tolerance (+15%) | `cards.cap_tolerance` | job (exists) |
| Per-night spend ceiling (3×) | `budget.night_ceiling` | job |
| Journal lane per active field: subfields and topics | `fields.active.<group>.openalex` | job |
| Journal lane on or off per field (off for AI and ML, PR #66) | `fields.active.<group>.journals` | job |
| arXiv categories per active field | `fields.active.<group>.arxiv` | job |
| Watch-list window, proven bar, per group | `watchlist.groups.<group>.{window_days, bar}` (default `watchlist.default_window_days`, `watchlist.bar`) | job (S5) |
| Watch-list refresh cadence, HF cap | `watchlist.{young_days, refresh_every_days, crossref_every_days, hf_every_days, hf_max_per_night}` | job (#55) |
| Day-0 judge on/off, bar, k, short-list size | `judge_day0.{enabled, bar, k, shortlist, pairwise_top}` | job (S5) |

---

## 7. Cost model

**Unit costs (measured):**
- Triage $0.000165 a paper (S4).
- A kept card $0.071 all-in with checks at list price (V7 held-out). The same with checks batched
  is ≈ $0.059 (estimated from measured tokens).
- Context (concept picks, background) $0.0012 a paper (V7).

**Triage volume for the active fields (measured, OpenAlex, 16–22 Nov 2026; section 13):**
≈ 2,800 arXiv and ≈ 3,000 journal papers a week. I allow up to ≈ 4,000 arXiv papers, because
assigning groups by arXiv category catches more than OpenAlex's subfields (estimated). That's
≈ 25,000–30,000 papers a month, ≈ $4.1–5.0 at $0.000165 each **(estimated)**. Before the focus
fields it was $5–7.

**Without the AI-and-ML journal lane (product decision on PR #66; section 13):** AI and ML comes
from arXiv and the curated lane only. The first real nights put that lane at ≈ 5,500 of the
≈ 7,000 journal papers in a 14-day look-back (measured, #55). Steady state is then
≈ 1,000–1,500 junk-filter requests a night, ≈ $0.10–0.14 a night at ≈ $0.0001 a request, so
**≈ $3–4 a month (estimated)**, down from ≈ $4.5–6. The first night with an empty seen list is
≈ 5,500 requests, ≈ $0.53 (estimated). The table below uses $3–4.

| Monthly line, $25 cap | Until S5 (judge off) | After S5 |
|---|---|---|
| Junk-filter triage, active fields only (no AI-and-ML journal lane) | ≈ $3–4 | ≈ $3–4 |
| Day-0 judge | $0 | ≈ $1–2 if Haiku (below) |
| Classics (weekly, ~1 in 15) | within the card count | within the card count |
| **Left for cards** | **≈ $19–21** | **≈ $17–20** |
| **Cards a day at $0.071 (checks at list price), before #38** | **≈ 8.9–9.9** | **≈ 8.0–9.4** |
| **Cards a day at $0.059 (checks batched), before #38** | **≈ 10.7–11.9** | **≈ 9.6–11.3** |

**Claims vs evidence (#38) is a per-card cost, so it lowers the card count.** The model is config
(`claims.model`); **the default model is chosen after the #38 eval** (it reports both).
All **estimated**, not yet measured: one Batch request per written card, ≈ 7k input tokens; output
≈ 1–2k for Haiku, ≈ 3–6k for Sonnet at effort medium (thinking included); plus the added sentences'
span check (≈ $0.0005).

| Per card, Batch API | Claims check | Card all-in (checks at list / batched) | Monthly at ≈ 300 cards |
|---|---|---|---|
| Haiku | ≈ $0.001–0.002 | ≈ $0.073 / $0.061 | ≈ $0.3–0.6 |
| Sonnet | ≈ $0.022–0.037 | ≈ $0.094–0.11 / $0.082–0.097 | ≈ $7–11 |

| Cards a day with #38, $25 cap | Until S5 (judge off) | After S5 |
|---|---|---|
| Haiku, checks at list / batched | ≈ 9.6–10.0 / 11.5–12.0 | ≈ 8.7–9.6 / 10.4–11.5 |
| Sonnet, checks at list / batched | ≈ 6.4–7.8 / 7.2–8.9 | ≈ 5.8–7.4 / 6.5–8.5 |

(Cards a day = (cap − fixed lines) ÷ 30 ÷ cost per card, with the fixed lines above: $3–4 until S5,
$4–6 after.)

**Day-0 judge estimate:**
- k = 3 judgements of 10 short-listed papers in each of the 5 active groups each night is 4,500 a
  month. At the measured triage rate per paper ($0.000165) that's ≈ $0.75, as a floor: a judging
  prompt is likely longer.
- Within-group pairwise comparisons of the top 5 add ≈ 10 pairs × 2 orders × 5 groups a night,
  ≈ $0.5–1 a month at a similar rate.
- A Sonnet-class judge costs ~20× this (config prices), about $25–35 a month, which the budget
  can't carry. S5 has to pick a setup that fits this line.
- All of this is **estimated**. Adding a field adds a group and its judge and triage cost; the
  pacer takes it from cards.

Monthly pacing lets light days carry over to heavy ones; the average stays the same. M1 replaces
every estimate here with run-log numbers after two weeks.

---

## 8. Backup and restore of reading state

Gestures, saves, collections, concept state and ranker state are made on the phone. Losing the
phone must not lose them.

- **Gestures are the source of truth.** They are appended locally and uploaded as daily segments
  to `sync/gestures/` (several times a day, and when the app goes to the background). Concept
  state and ranker state can be rebuilt from the full gesture log plus `cards/concept-index.jsonl`.
  Bundles expire after 90 days, so the job keeps that small index of which slide explains which
  concept, for every card ever published.
- **Snapshots** speed up a restore: `sync/state/latest.json` after every sync, plus a weekly
  snapshot, with the last 8 kept.
- **Restore on a new phone:** enter the credential → the app downloads the latest snapshot and the
  gesture segments after it, replays them, and fetches unexpired bundles plus `cards/kept/`.
  Tested in M1b with a wipe-and-restore check: the state after restore must equal the state
  before.
- **A second copy** guards against a lost or misbehaving phone and against bad writes: each week
  the job copies the snapshots and gesture segments into the `job` bucket, which the phone's
  credentials can't reach. In M1 I'll check whether the chosen provider has object versioning
  and turn it on if so.
- The job only reads `sync/`. The phone can't write to `cards` or `job` at all.

---

## 9. Failure alerts

A stale feed should never be the first sign of a problem.

- **Each run writes `cards/status.json`:** last successful publish, the last closed night
  (`last_night`: cards, close reason, failures by stage with the error class, pacer numbers),
  `cap_notice`, the active alert titles, and `notices` with `line` (the first notice: the feed's
  quiet line). Notices are fixed wording, never content (#56).
- **The phone's status screen** shows it, and the feed shows a quiet line (no notification, §5)
  when:
  - the last publish is older than 36 hours;
  - the last night published zero cards;
  - the cap limited cards;
  - R2 use or Actions minutes are near their limits (the status screen shows both meters);
  - the last run failed (#56).
- **The job opens an issue in the private job repo** (`gh issue create`, with `issues: write`)
  when:
  - a run fails;
  - a night closes with a failed stage (#56);
  - the night ends with zero cards (#56: only nights whose cards stage really ran, so dry runs and
    the placeholder before #57 don't alert every night);
  - a source fails 3 nights running (not built yet);
  - an arXiv set is given up for the night (`Source failed: arXiv (<night>)`, #78): the night
    still publishes from the other sets and sources;
  - the cap limits cards (labelled `needs-decision`);
  - R2 use passes 50% of a free-tier limit (section 4);
  - the month's Actions minutes are projected past 1,300 (section 2);
  - a submit run starts more than `job.late_alert_minutes` (60) after its cron (#55: GitHub
    started scheduled runs 12–17 hours late and dropped most collect runs); closed by the next
    on-time submit. Every run logs "started at least N min after its schedule" from
    `FF_SCHEDULE`, the cron that fired (a lower bound: the cron string doesn't say which hour of
    a range fired). Schedules are plain UTC crons;
  - a night record can't be read (collect runs skip it; other nights carry on).
- **Spend in the ledger:** each batch's measured cost (`usd`) goes into the month's
  `ledger/YYYY-MM.json` as a keyed entry (`<night>:<stage>:<batch>`), so a re-run never counts it
  twice. Spend the stages couldn't measure goes in config `ledger.adjustments` (versioned,
  applied once per id; the first real nights' $3.82 is the first). **Every run compares the
  ledger with the Console:** `ledger.console` holds the Console's figure for the nightly
  workspace up to a date, read by the owner; the ledger's entries up to that date are compared
  and a gap over max($0.25, 10%) opens an issue. Reading the Console figure automatically needs an
  Admin API key in CI (a needs-decision issue).
- **Every night-time model call goes through the Batch API:** night stages get a client that
  exposes only `messages.batches` (`night.BatchOnlyClient`); a regular call fails, and tests fail
  if a stage or any `frontier_feed` code calls the regular Messages API.

  Issues are deduplicated by title per day and closed automatically by the next good run. GitHub
  notifies the owner according to their notification settings; that's outside the app, so it
  doesn't break "no notifications".

  **Delivery (#56).** Checked 2026-12-12 (#55): the owner wasn't watching the private repo, so the
  first nights' 16 alerts reached nobody. Now every alert issue is **assigned to the repo owner and
  mentions them**, with the login read from `GITHUB_REPOSITORY_OWNER` at run time. An open alert
  that already exists gets the assignee added.
  - GitHub's docs (about notifications, default subscriptions) list being assigned and being
    @mentioned among the ways you're subscribed to a conversation, separately from watching a repo.
  - If the assignee or label is refused, the issue is opened without it; the mention still notifies.
  - The owner checks once that participating notifications go to email or the app, then runs the
    watchdog with `inject_failure` and confirms that the notification arrived
    (`deploy/job-repo/README.md`).
- **A watchdog workflow** in the private repo runs mid-morning. It opens an issue if
  `status.json` wasn't updated overnight, which catches a run that never started.

---

## 10. Build order and acceptance

**M1a: nightly job (backend; no phone yet).**
1. Card schema file + contract test (first code PR).
2. `storage.py` and `jobstate.py` (stage machine, ledger); private job repo with submit and
   collect workflows at a pinned ref.
3. **Focus fields** (section 13): active groups from arXiv categories and OpenAlex subfields and
   topics, replacing `pipeline.yaml`'s hand-written field list, its "Other" catch-all and
   triage-assigned fields (requirements §7). Paused fields aren't fetched. Junk-filter prompt
   shortened, with the "AI or ML is the core contribution" rule for pharma and health; triage
   switched to the night flow.
4. Watch list collecting, signals and criticism; day-0 judge built but off.
5. Pacer, run log, status file, alerts, watchdog.
6. Cards end to end via the V7 code, with JATS extraction for journal papers not on arXiv. **Built in #57**
   (section 1, "Built in #57"); the 7-night check runs once it is merged.

**Done when:**
- 7 consecutive nights publish bundles that pass the contract test;
- spend stays within the paced budget (ledger vs console);
- a test confirms no card text, profile or gesture content appears in Actions logs;
- an injected failure produces an issue and a status line.

**M1b: bare feed (Android).** Set-up screen and encrypted credential, sync worker, feed with the
generic slide renderer, source sheet, gesture capture and upload, snapshots, restore, status screen,
release workflow.

**Done when:**
- a week of daily syncs on test bundles runs without errors;
- the wipe-and-restore test passes on a second device;
- the slide step-down rate is logged;
- unit tests cover rotation and expiry, and UI tests cover the main gestures.

**M1c: real cards reach the phone.** Until #38 ships, real bundles go to `cards/review/`, which the
app doesn't read. M1b is developed on bundles from the eval sets, which stay private.
**Done when:** #38's eval passes and its output (`claims_note`, downgrade or drop) is in the bundle.

**M2: full app.** Explore, Saved and collections, daily marker, end-of-feed line, offline cache and
prefetch, concept tracker, concept state feeding the writer, weekly classics.
**Done when:** concept statuses move only on reached slides (unit tests), the writer receives
statuses, and the app works offline with prefetched bundles.

**M3: ranking.** Affinity, rotation, exploration, decay, spacing, why-picked; knowledge map
(concept levels from a cached Haiku tag made by the job); live A/B of card prompts; S2 embeddings
for near-duplicate merge and spacing; proven picks at full strength once S5 has set the bars.
**Done when:** ranker unit tests pass, A/B metrics appear in the run log, and the near-duplicate
merge is measured.

**M4: polish.** Gesture tuning from usage, figure handling, maths rendering (S3), faithfulness edge
cases.

---

## 11. Risks and deferred items

| Risk | Plan |
|---|---|
| Batch API slow on a night | The stage machine resumes; the morning deadline publishes what's ready; the feed keeps serving unexpired cards |
| Scheduled workflow not fired | The watchdog run raises an issue (section 9) |
| Actions minutes run out (no payment method → blocked, never billed) | Designed for ≤ 1,500 a month; measured per run; alert at a 1,300 projection; cut polling, then sparser collect runs (section 2) |
| R2 free tier exceeded | The job meters operations and storage; alert at 50% of a limit (section 4) |
| Thin supply in the small slot | No longer expected for space: astrophysics and cosmology gives ≈ 730 arXiv and ≈ 700 journal papers a week (measured, section 13). The empty-field fallback still fills a turn if a group runs dry; the run log counts how often |
| The phone's storage credentials leak | Two bucket-scoped tokens, revocable, 1-year expiry, never in the APK; weekly backups out of the phone's reach (Q2) |
| Watch list grows large | Refresh in bulk: OpenAlex `|` filters of up to 100 IDs (verified), each list call metered at $0.10 per 1,000 against the free daily allowance (S4 code); Semantic Scholar batch lookups; rows expire at the window |
| Wikipedia licence (CC BY-SA) on background text | Background citations carry title and URL; the source sheet shows them |
| A bad merge on `main` breaks the night | The job runs a pinned ref; bumping it is a reviewed PR in the private repo |

**Deferred:**
- an on-demand card proxy (only if end-of-feed hits show the need, §8);
- the VPS;
- a database server;
- near-duplicate merge (M3, S2);
- maths rendering (M4, S3);
- live A/B (M3).

---

## 12. Evaluation harness

- **Paper sets** (#17): dev, held-out and retired sets in `eval/`. Paper lists are committed; texts,
  cards and outputs stay in `eval/out/` (gitignored). The held-out set is for lock decisions only.
- **Runner:** `eval/v7_eval.py` runs the real pipeline code (`backend/frontier_feed/cards/`) on a
  set, with the Opus judge (`eval/judge.py`, yes/no criteria, pairwise in both orders), limit
  checks, gate agreement with the judge, and cost per kept card. The nightly job and the eval
  share code, so an eval measures what ships.
- **Prompt changes** carry an eval summary in the PR description, enforced by the hard-rules
  check (#29). Card prompts use the card eval on the dev set; other prompts use the eval named in
  their issue. Evals run on the engineer's machine within the issue's budget, never in CI.
- **#38** adds its own eval: `eval/claims_eval.py` on `eval/claims_set.yaml` (14 papers whose
  claims were publicly challenged, each with its sources, and 13 normal papers), reporting
  agreement, false alarms and stated-limitations coverage per model. M1c waits on it.
- **Selection evals** (S5): backtests of the watch list against later outcomes, and blind agreement
  of the day-0 judge with expert picks. They use the job state's history.
- **Live A/B (M3):** the job assigns a prompt version per paper at random and records it in the
  card (`prompt_version`). The phone's synced gestures give completion and drop-off per version.
  The run log reports them weekly. Quality is learned live; the owner is never asked to rate
  cards (DECISIONS 2026-12-05).

---

## 13. Focus fields: groups, sources and volumes

DECISIONS 2026-12-06 (focus fields): the feed draws from a few active fields, and paused fields
aren't fetched.

**Groups come from metadata, never from a model** (requirements §7). `groups.py` assigns each
candidate to one active group, or drops it if it matches none:

| Group (share) | arXiv categories | Journal lane (OpenAlex primary topic) |
|---|---|---|
| AI and ML (⅓ of the main share) | cs.LG, cs.AI, cs.CL, cs.CV, stat.ML, cs.NE, cs.MA, cs.IR | **None** (dropped, product decision on PR #66; `journals: false`). Subfields Artificial Intelligence (1702) and Computer Vision and Pattern Recognition (1707) still assign the group to arXiv papers by their OpenAlex topics and to curated-lane journal papers |
| Robotics and self-driving (⅓) | cs.RO | Robotics topics (e.g. T10653 Robot Manipulation and Learning, T10586 Robotic Path Planning) and T11099 Autonomous Vehicle Technology |
| AI in pharma and health (⅓) | q-bio (BM, QM, GN, MN, TO, CB) or physics.med-ph, **together with** an AI category above. Not eess.IV: it's general image processing, so it would pull ordinary vision papers out of AI and ML | Subfields Health Informatics (2718), Radiology (2741), Drug Discovery (3002), Pharmaceutical Science (3003), Pharmacology (3004), Biomedical Engineering (2204), **with** a topic in subfield 1702 or 1707; **plus** the reverse (`journal_also.ai_primary`, DECISIONS 2026-12-16): primary subfield 1702 or 1707 **with** a topic in one of those health subfields |
| Space, astrophysics and cosmology (part of the ~15% slot; scope changed on PR #63) | astro-ph.CO, astro-ph.HE, astro-ph.GA, astro-ph.SR, astro-ph.EP, gr-qc (hep-th only when cross-listed into those) | Subfield Astronomy and Astrophysics (3103); topics T10025 Black Holes and Theoretical Physics, T11090 Dark Matter and Cosmic Phenomena, T10325 Astro and Planetary Science, T10406 Planetary Science and Exploration |
| Quantum (part of the ~15% slot) | quant-ph | Topics T10682 Quantum Computing Algorithms and Architecture, T10020 Quantum Information and Cryptography |

- **Precedence**, when a paper matches several groups: pharma and health → robotics → quantum →
  space → AI and ML. The more specific group wins, so an ML paper on drug discovery lands in
  pharma and health. An arXiv paper also gets its OpenAlex topics, so a cs.LG health paper with no
  q-bio cross-list still reaches pharma and health. The health signal may be any of a paper's OpenAlex topics
  (#54), so an AI-primary journal article with a secondary health topic also moves to pharma and
  health; the journal lane's fetch still asks for a health primary topic.
- **No AI-and-ML journal lane** (product decision on PR #66, owner agreed). AI and ML comes from
  arXiv plus the curated lane. Reasons: S4's CS journals qualified at 5%, the lowest of any lane,
  and the lane was ≈ 5,500 papers per 14-day look-back, the bulk of junk-filter volume (measured,
  below). Journals and preprints stay for pharma and health, quantum and space; robotics keeps its
  journal lane too (the decision didn't cover it). An AI journal paper still reaches the feed
  when the curated lane links it. **Side effect for pharma and health:** AI-primary journal
  articles with a secondary health topic (≈ 250 a week, measured 16–22 Nov, the "+250" in the
  table below) used to arrive through the AI-and-ML lane and land in pharma and health; they're no
  longer fetched by that lane. **Brought back (DECISIONS 2026-12-16, owner agreed):** one more
  filter on the pharma-and-health lane, `fields.active.pharma_health.journal_also.ai_primary`:
  journal articles whose primary subfield is 1702 or 1707 and that have a topic in a health
  subfield. It can't overlap the main pharma-and-health filter (that one needs a health *primary*
  subfield), and `assign()` already puts these papers in pharma and health. Cost: ≈ 250 papers a
  week (measured 16–22 Nov), about a third without an abstract and dropped free, so ≈ 700
  junk-filter requests a month at ≈ $0.0001, **≈ $0.07–0.11 a month** (estimated), plus ≈ 3
  OpenAlex list pages a night (≈ $0.01 a month of the free allowance, estimated). The run log's
  `openalex:pharma_health:ai_primary` count measures it.
- **"AI or ML is the core contribution"** can't be read from metadata. Metadata makes the paper a
  candidate, and the junk filter checks the rule as a scope check, as it already does for the
  interfaces rule. The group still comes from metadata.
- **Scope config changes:** `scope.arxiv_sets` becomes `[cs, physics, eess, q-bio, stat]`. `math`
  is dropped, because it's a paused field. `groups.py` drops everything in those sets that matches no
  active group before triage, so paused fields cost nothing. `arxiv_out_of_scope_primary`
  no longer drops q-bio papers that are cross-listed into an AI category; `scope.openalex_fields` is
  replaced by the per-group subfields and topics above. All IDs are in config with their source
  (api.openalex.org, checked 2026-12-06).
- **Quantum and space get the same scope check.** quant-ph also holds foundations and quantum
  optics, but the scope is "quantum computing and information". The space group is astrophysics
  and cosmology (product decision on PR #63): astro-ph and gr-qc also hold formal gravity, plasma
  and instrument papers, and the check keeps what's out there and how it works (black holes, dark
  matter and energy, cosmic expansion, the CMB, gravitational waves, galaxies, stars, exoplanets,
  planets and moons, mission discoveries; theory too), and drops spacecraft and instrument
  engineering, space plasma and heliophysics. The junk filter checks both, like pharma and health.
  The group still comes from metadata.

**Volumes (measured, OpenAlex counts for 16–22 Nov 2026, $0.025 of the free allowance):**

| Group | arXiv a week | Journal articles a week |
|---|---|---|
| AI and ML (primary subfield 1702 or 1707) | 2,185 | 2,232 (not fetched since PR #66) |
| Robotics and self-driving (topics above) | 485 | 206 |
| AI in pharma and health | 58–83 (health subfield + AI topic, or the reverse) | 279 (+250 the other way round, mostly already counted in AI and ML; fetched again by `journal_also.ai_primary` since 2026-12-16) |
| Quantum (topics above) | 275 | 172 |
| Space and aerospace (old scope, replaced on PR #63) | 10 | 74 |
| Space, astrophysics and cosmology (PR #63, measured) | 728 (S4's week, by category) | 697 (OpenAlex count) |
| **Active total, de-duplicated** | **≈ 2,800** | **≈ 3,000** (≈ 750–1,350 without AI and ML, estimated below) |

- **The rows overlap,** so they add up to more than the total. Some robotics topics sit in the AI
  and Computer Vision subfields, and "AI primary with a health topic" is already in AI and ML. The
  arXiv total is a measured union: 2,185 (AI and CV subfields) + 544 (active topics outside them) +
  58 (health primary with an AI topic). The journal total is the rows summed (≈ 2,960), which
  slightly overcounts.
- For comparison, all arXiv that week was 8,676 in OpenAlex, which matches S4's 8,649 from arXiv
  itself (16–22 Nov). The active fields are about a third of it.
- S4's journal-lane rates (#34) only partly apply: that lane was six whole OpenAlex fields
  (≈ 23,000 a week); this one is about 3,000.
- arXiv's own category counts weren't measured: the arXiv API rate-limited the counting script
  (HTTP 429). M1a's first nights measure them from the OAI-PMH harvest; section 7 allows for
  up to ≈ 4,000 arXiv papers a week.
- **#54 re-measured on S4's triaged week with `groups.py` (measured):** the active groups hold
  4,479 of S4's 9,070 arXiv papers (49%), more than the ≈ 2,800 above, because cross-listed
  categories count too. AI and ML 2,917, robotics 651, quantum 543, pharma and health 261, space
  107. Pharma and health is broader than the 58–83 above: an AI paper with a health topic anywhere
  in its OpenAlex topics qualifies, and the scope check then drops about a third of the group. At
  ≈ $0.0001 a paper (measured in the #54 eval), arXiv plus the journal lane (≈ 7,500 a week)
  is ≈ $3 a month of junk filtering (estimated). After the space change on PR #63 the space group
  is 728 arXiv and 697 journal papers a week (measured), adding ≈ $0.6 a month (estimated).
- **Corrected by the first real nights (#55, measured 2026-12-12):** the estimate above was low.
  Rebuilding the four nights that ran (8–11 Dec) from the same code gives 8,100–10,900
  junk-filter requests a night. The journal lane over the 14-day look-back is ≈ 7,000 papers, of
  which ≈ 5,500 are AI and ML journal articles: the AI-and-ML journal lane was never measured
  before. At ≈ 1,690 input and 45 output tokens a request (calibrated on the #54 eval), the four
  nights come to $3.80 (estimated) against **$3.82 in the Console**. Those nights were all
  first-night sized because nothing was marked seen (the `open_nights` bug).
  - **First night with an empty seen list:** ≈ 11,000 requests, ≈ $1.05 (estimated).
  - **Steady state, once seen works:** new arXiv papers (≈ 900–1,300 a day in the groups) plus
    new and newly indexed journal articles (≈ 500 a day), so ≈ 1,500–2,000 requests and
    ≈ $0.15–0.19 a night, ≈ $4.5–6 a month (estimated; measured once real nights run).
- **After dropping the AI-and-ML journal lane (PR #66; estimated from the measurements above):**
  - **Journal lane:** ≈ 7,000 − 5,500 ≈ 1,500 papers per 14-day look-back, about 750 a week.
    Summing the non-AI rows of the 16–22 Nov table gives more (≈ 1,350 a week: robotics 206,
    pharma and health 279, quantum 172, space 697; the rows overlap a little). The two counts
    come from different windows and dates; the run log settles it.
  - **First night with an empty seen list:** ≈ 11,000 − 5,500 ≈ 5,500 requests, ≈ $0.53.
  - **Steady state:** new arXiv papers (≈ 900–1,300 a day) plus new non-AI journal articles
    (≈ 100–200 a day, the ≈ 500 above scaled by 1,500 / 7,000, with room for the higher count),
    so ≈ 1,000–1,500 requests and ≈ $0.10–0.14 a night, **≈ $3–4 a month**. Measured once
    real nights run with `seen` working.
- **Abstracts:** 98 of 279 pharma-and-health journal articles that week had no abstract in OpenAlex
  (35%, measured), so they're dropped for free. Publisher abstract sources are a later question.

**Sources for AI in pharma and health:**
- **arXiv:** q-bio and physics.med-ph papers cross-listed with an AI category (not eess.IV, see the table), plus
  AI-category papers whose OpenAlex topics are in a health subfield.
- **Journals:** the OpenAlex filter above covers medical-AI journals without a hand-written list.
  The top venues that week were mostly broad or clinical journals, e.g. Scientific Reports, Journal of
  Medical Internet Research, npj Digital Medicine. The largest was Annals of Oncology (42), most
  likely conference abstracts, which the junk filter has to catch; M1a checks this.
- **Preprint servers:** medRxiv (31 of 312 works with an AI topic that week) and bioRxiv (36 of
  1,196), measured in OpenAlex. Adding them is a source decision, so it's open question Q5 (#50).
- **Curated lane (#51, owner decision 2026-12-16):** health AI has no high-volume curated source
  (every candidate measured at ≤1 in-scope item a week), so the group comes mostly from the
  firehose. Added, config only (`sources` in `config/pipeline.yaml`):

  | Source (`name`) | Tier | Adapter | Links to paper | Expected yield |
  |---|---|---|---|---|
  | Nature Medicine News & Views (`nm_news_views`) | 1 | `openalex_commentary` (2026-12-17) | companion article, from OpenAlex references | ~1/week, ~1 in 4 in scope (one issue, measured). OpenAlex `type:other` is ~7 in 10 N&V (70 vs 49 in 2026, measured) |
  | Nature Machine Intelligence News & Views (`natmachintell_news_views`) | 1 | `openalex_commentary` (2026-12-17) | companion article, from OpenAlex references | ~0.4/week, ~1 in 4 health (titles, opinion); also feeds AI and ML. OpenAlex `type:other` = its 21 N&V in 2026 (measured) |

  Doctor Penguin (Substack) was added, then **dropped** (2026-12-17): Substack refuses GitHub's
  runners (403) and it hadn't posted since July.

  **Held** until measured from a machine that reaches them: NEJM AI editorials, JAMA Invited
  Commentary (AI), Lancet Digital Health Comments. **Not added:** Nature Biotechnology N&V and
  Research Highlights, NRDD Research Highlights, npj Digital Medicine Comments, *Ground Truths*,
  *The Signal*. Measured counts and lag for the added sources come from a `curated.signals` /
  `curated.attach` run for 1–30 Nov 2026 on the owner's machine (#51).

**Rotation (phone):** turns follow `fields.active.<group>.share`. Exploration slots pick subfields
inside the active groups that the reader has barely met; paused groups never appear (requirements
§7). Classics start at ~1 in 15, only when surprising and still relevant.

---

## Decisions and open questions for the product channel

**Decided on #48** (owner agreed in the product channel):
- **Q1, storage: Cloudflare R2**, with three buckets:
  - `ff-cards`: the job writes, the phone reads;
  - `ff-sync`: the phone writes, the job reads;
  - `ff-job`: job state and backups, with no phone access.

  R2 tokens are scoped by bucket, so separate buckets are what give each credential only what it
  needs. R2 may need a payment method even on the free tier, so the job meters its own use and
  alerts at 50% of the free limits (section 4). No silent bill.
- **Q2, the phone's credentials: two tokens:**
  - "Object Read only" on `ff-cards`;
  - "Object Read & Write" on `ff-sync`.

  One QR code carries both, they expire after 1 year, and the status screen reminds 30 days before
  expiry. They're Keystore-encrypted on the phone (section 4).

  If the phone is lost: someone could read cards, gestures and state, and write or delete in
  `ff-sync`. They can't change the published cards or touch the job's state and backups.
  Revoking both tokens in the Cloudflare dashboard is enough, and the weekly backups in `ff-job`
  restore anything deleted.
- **Q4, cards a day:** `requirements.md` §10 is updated once S5 and #38 have measured their costs,
  not now. With the focus fields the estimate is ≈ 8.5–11 a day until S5 and ≈ 7.5–10.7 after
  (section 7).
- **Actions minutes:** budget ≤ ~1,500 a month, with no payment method on GitHub, measured in M1
  (section 2).

**Q5 (open, #50). Sources for AI in pharma and health.** Measured in section 13:
- medRxiv and bioRxiv together add ≈ 67 AI-topic preprints a week. That's about as many as arXiv
  gives the group.
- No high-volume curated health-AI source exists; three small ones were added on #51.

Adding sources is a product decision (how-we-work §8). My recommendation:
- add medRxiv and bioRxiv through OpenAlex, filtered like the journal lane (AI topic plus a health
  subfield), at ≈ $0.05 a month of triage (estimated);
- pick curated health-AI sources in a small follow-up issue, verified the way S4 verified the
  others.

Until then, M1a ships the group with arXiv and the journal lane only.

**Q3. Architecture brief §18 (decided on #5):** prompt PRs don't run the eval in CI. The PR
description carries the eval summary (#29's rule), and no API key goes into public-repo CI. The
brief is corrected in this PR.

Other open items are tracked by their own issues: S2 (#3), S3 (#4), S5 (#35), #38 claims vs
evidence, and #17 eval sets.

---

# Stage details (from the spikes and tests)

## Card stage (V7, #24)

Real M1 code in `backend/frontier_feed/cards/`; `eval/v7_eval.py` runs it on the paper sets.

**Locked 2026-12-06 (#45).** Held-out: 16/20 kept, 1 of 595 sentences unsupported, $0.071 per kept
card (≈ 8.4–9.4 cards/day at $25; ≈ 10–11 with the checks on the Batch API, estimated). The Opus
judge preferred the unchecked T1 cards on stated limitations; that gap is #38's (cited limitations,
plus a note when claims outrun evidence), required before cards reach the phone.
- **M1 note:** run the trim, hook check and gate as batches in the nightly job (they ran
  synchronously in the eval); it halves their cost and doesn't change which cards are kept.

| Module | Does |
|---|---|
| `extract.py` | S1 extractors (arXiv HTML, LaTeX source) moved from the spike; `key_sections` picks introduction, results (a results heading, else the body sections between introduction and conclusion, else the unheaded main text) and conclusion |
| `context.py` | Concept picks (Haiku, "the concepts the result needs, usually 2–3", capped at 3) and Wikipedia lead sections, matched by Haiku and cached per concept (T1) |
| `concept_state.py` | Reads the concept state stub `config/concept_state.local.yaml` (gitignored; example committed). new → full, learning → reminder, familiar → skip; unlisted = new |
| `evidence.py` | Evidence level from metadata (journal ref, a non-arXiv DOI, a journal venue → peer-reviewed; else preprint) |
| `documents.py` | Citations documents: paper key sections + abstract, metadata, commentary, one per background concept; fills the prompt's placeholders |
| `parse.py` | Labelled lines → fields → sentences with their citations; `EXPLAINS` (concept @ slide) for the concept tracker; the JSON slide shape |
| `checks.py` | Span check; uncited-sentence rule; quality gate; outcome and rewrite reasons |
| `claims.py` | #38: claims vs evidence and stated limitations (below) |

### Choices worth knowing
- **Model calls are injected** (`ask(system, body, schema)`), so the checks are unit-tested
  without the API, and the caller picks the model and counts tokens.
- **Uncited-sentence rule:** the hook is one slide (headline + line). An uncited sentence is
  checked against the de-duplicated citations of its slide's other sentences. If supported, it
  takes them (marked `inherited`). Otherwise it is deleted, and so is a sentence on a slide with
  no citations. A checked field left empty (e.g. a deleted headline) fails the card.
- **Checker answers missing an item** are re-asked once, for the missing items only. An item still
  missing fails the card (span check) or deletes the sentence (uncited rule). Unsure never passes.
- **"Partial" passes the span check,** as in T2. Only "not supported" or "not checked" fail.
- **The gate runs even when the faithfulness checks failed,** so a rewrite gets every reason at once.
- **Gate checks (#40, #43):**
  - **(a) Hook:** Opus at effort low checks the headline and line only. It fails a hook the reader
    can't follow, including one with an undefined term or notation in it. Haiku and Sonnet agreed
    with the Opus judge on hooks only 48% of the time, always on the strict side.
  - **(b) Understood:** Haiku checks whether the whole card conveys what was found and why. It
    agreed with the Opus judge 83% of the time, against Sonnet's 32%, at 1/14 of the cost.
  - Both checks see the paper's metadata and abstract, as the judge does.
  - Undefined terms in the body are rewrite hints, and their count is logged per card. The
    rewrite is told to cut them or replace them with plain words, and to explain only the
    concepts the result needs.
- **Word caps (#43):**
  - A slide may run over its cap by `cards.cap_tolerance` (starting at +15%).
  - Beyond that, Haiku trims the slide to its cap. It may only shorten or drop sentences, never
    merge them, so each kept sentence keeps its own citations.
  - Shortened sentences are span-checked again. One that fails goes back to its original text.
  - Only a slide still over the tolerance after the trim fails the card.
- **Budget pacing is monthly (#43; M1 pipeline work):**
  - Each night's card budget is (cap − spent this month) ÷ nights left, so light days carry
    over to heavy ones.
  - A per-night ceiling (config, starting at 3× the even share) stops one night from spending
    the month.
  - Fixed costs (triage, checks) come out first; the rest decides how many cards are written.
- **Concept limit:** `cards_eval.py`'s limit check now flags more than 3 concepts (was 2).

### Claims vs evidence and stated limitations (#38)
- **One request per card** (`prompts/claims_v1.txt`, structured output, Message Batches through
  `BatchOnlyClient`) in round 4 with the other checks. Input: the card's paper document (abstract +
  key sections, the same text the writer cited), the paper's limitations section when
  `key_sections` didn't pick it (`extract.limitations_text` / `limitations_from_text`; the writer's
  input is unchanged), and the card's result slide. No title or authors.
- **Output:** per headline claim a gap score 0–3 (0 in proportion, 1 slight stretch, 2 overstated,
  3 clearly overstated) with quotes; per stated limitation a plain sentence, quotes and whether the
  card already says it; a one-sentence note when a claim scores ≥ 2.
- **Citations without the Citations API** (it can't be combined with structured output): every
  quote is located verbatim in the paper text in code (whitespace and typography normalised) and
  becomes a char-location citation. Claims, notes and limitations whose quotes aren't found are
  discarded and counted. A citation into the limitations section points at one extra paper
  document (`claims.extend_docs`).
- **Verdict** = the worst located claim's score against `claims.overstated_at` / `claims.drop_at`,
  with three guards (PR #70 review): a claim is scored only when its own quote is located; if an
  unlocated claim was scored overstated and no located claim is, the verdict is unclear (never
  supported); a drop needs at least one located evidence quote, else it's overstated (downgrade).
  Unclear also when nothing could be scored or the key sections have no results (no call then).
- **Quote locating:** case-sensitive and verbatim up to NFKC, typographic quotes and dashes,
  invisible characters (soft hyphens, zero-width), whitespace runs, and words split by a hyphen at
  a line break. At least 5 words. A quote found more than once is kept only when every occurrence
  reads the same (a claim repeated in abstract and introduction); the first is cited. Otherwise
  it's rejected.
- **The note is per claim** in the answer; the one shown is the worst claim's own.
- **Limitations-section citations** point at their own document (`PAPER LIMITATIONS SECTION:`,
  shown as "<title> (limitations section)"), so their offsets are never read against the paper.
- **The limits block (owner's decision on #38, 2026-12-16):** its own block on the limits slide,
  below the writer's result text, with its own word cap (`claims.limits_block_words`, ~40). The
  note comes first, then the stated limitations the card lacks, most important first, while they
  fit (field `LIMITS`; in the bundle the result slide's `limits` list). The writer's result text
  keeps its full cap and is never trimmed to make room: the trim only reads the RESULT field, and
  `check_bundle` checks the block against its own cap, separately from the result. Run after the
  span check and the uncited rule; then the checker model span-checks each added sentence
  (`span_check_added`, through the night's replay `ask`); a failing one is deleted.
- **Decision (`claims.decide`):** clearly overstated → drop; overstated → downgrade (note +
  `claims_note` + `claims.downgrade_penalty` off the prior score). If the note can't be verified:
  `on_note_failure: downgrade` (owner's decision) keeps it downgraded with no note and
  `claims.unverified_claim: true` in the bundle. Supported or unclear → keep. **A failed check**
  (batch error, truncated or unparsable answer) never ships unchecked: retried in the next round
  up to `claims.max_retries` (1) a night, then (or at publish) `on_check_failure: hold` (owner's
  decision) holds the card for the next night (outcome `held`, counted in the run log). Only keep
  and downgrade are built.
- **Wiring (`claims.Check`, the night's claims hook):** runs on every pass for a card that passed
  the gate, through the paper's replay cache (`pipeline.Requests` over `rounds.Calls`), so its
  requests go out in the night's Message Batches rounds (`BatchOnlyClient`), resume across collect
  runs like every other card call, and are booked in the ledger as card spend.
  - The round after the gate: the claims request (model `claims.model`). Abstract-only papers get none (unclear, kept).
  - One more round, only when something was added: the added sentences' span check (`cards.checker_model`).
  - A failed answer is forgotten and asked again next round; the retry count is in the paper's
    state (`claims_memo`), reset when the card is held, so the next night asks afresh.
  - Added sentences whose span check isn't answered by publish are deleted (an overstated card
    then ships as an unverified downgrade); a span request that fails is treated the same way.
  - Each pass rebuilds the limits block from the cached answers (the check is idempotent).
  - The paper's limitations section comes from full-text fetching (`fulltext.Text.limits_text`:
    `extract.limitations_text` on sections, `limitations_from_text` on pypdf text), stored with the
    paper's key text; papers carried from before #38 have none.
  - Counts per paper (`claims_*`) and per night (`claims:<action>` in the stage counts); no text.
- **Budget:** the pacer's cold-start cost per kept card is `budget.cost_per_kept_card_usd` plus
  `claims.est_usd_per_card` for the configured model (estimated: Sonnet $0.037, Haiku $0.002);
  once measured, the running cost per kept card includes the check. `budget.fixed_per_night_usd`
  no longer reserves anything for the check (0.2 → 0.15).
- **Phone:** the result slide shows the limits block as its own muted paragraph below the result
  text; its sentences open their source on tap like any other. The claims note also stays a tag on
  the hook. `claims.unverified_claim` is data only (nothing shown).

## Ingestion, filters, triage and prior score (spike S4, #28)

Real M1 code in `backend/frontier_feed/`; the spike runner is `backend/spikes/s4_selection.py`.
Results (volumes, owner verdict) are in the S4 report on #28; this section records the engineering.

**Superseded in part by DECISIONS 2026-12-05 (selection, proven lane):** the triage here scores
importance on day 0 and takes the field from the model. In M1, firehose triage becomes mainly a
junk filter, the field comes from metadata, and hype moves to the card stage. Ingestion, merge,
free filters, the curated lane and the batch plumbing carry over; S5 sets the rest.

### Module layout
| Module | Stage |
|---|---|
| `ingest/arxiv.py` | arXiv firehose via OAI-PMH, `arXivRaw` format; id lookups via the arXiv API |
| `ingest/openalex.py` | journal firehose (list + filter, cursor paging, seeded `sample`), free single-DOI lookups, usage metering from `meta.cost_usd` |
| `ingest/feeds.py` | curated tiers 1, 2, 4: RSS/Atom with paging, paper-link extraction, per-source counts |
| `ingest/commentary.py` | journal News & Views from OpenAlex, companion paper from references (Crossref fallback) |
| `ingest/community.py` | tier 5: Hugging Face Daily Papers, Hacker News (Algolia) |
| `ingest/crossref.py` | retraction check (`updated-by` type retraction/withdrawal); reference lists (APS *Physics*) |
| `ingest/semantic_scholar.py` | related papers for triage (recommendations, else references); missing abstracts |
| `merge.py` | exact-key merge (arXiv ID, DOI, OpenAlex ID) with union-find |
| `filters.py` | free filters, link freshness, the community nomination rule, lane |
| `triage.py` | Haiku triage on the Batch API with a JSON-schema structured output |
| `prior.py` | composite, capped signal bonus, hype penalty, reject rule |
| `http.py` | one polite client: per-host intervals, retries on 429/5xx, disk cache, secrets redacted |
| `config/pipeline.yaml` | every weight, threshold, source and field mapping, each with its reason |

### Choices worth knowing
- **arXiv "new in the window" = v1 date in the window.** OAI datestamps are the last metadata
  change and the `arXiv` format's `<created>` is the latest version's date (a 2011 paper showed
  a 2026 date), so the harvest uses `arXivRaw` (every version's date). A backfill harvests
  datestamps from the window's start **up to the run date**: a paper revised after the window
  carries a later stamp (S4's first run stopped 4 days after the window and missed them). The
  nightly job harvests the previous day's stamps and keeps v1 papers.
- **Several outlets covering one paper count as one signal** (requirements §4): the bonus is the
  strongest tier's, then capped; never a sum over outlets.
- **Retractions:** OpenAlex lists drop retracted works by default; every other DOI (curated
  lookups, arXiv papers with a DOI) is checked at Crossref (`updated-by` retraction/withdrawal).
- **Batch IDs:** `custom_id` is the item key when short, a hash when long (the API allows 64
  characters); triage rows carry their batch ID so a re-collected batch is never counted twice.
- **Commentary links are filtered by age** (`link_max_age_days`, start 180). Commentary cites
  background papers too; only a recent linked paper gets the signal. Older ones are counted
  ("linked old") and left to the classics job.
- **APS *Physics* pages refuse scripts (403)**, so its covered paper comes from the article's
  Crossref reference list. A Synopsis cites only the covered paper.
- **Nature has no type-specific RSS**, and nature.com serves GitHub's runners a bot-check page
  (17 Dec), so News & Views come from OpenAlex. Nature's own N&V and Research Highlights can't be
  told apart from its news there (all `type:other`, d41586), so `nature_news_views` is off until
  the owner decides; `nature_research_highlights` is removed.
- **OpenAlex can't group by date**: daily counts are one `per_page=1` call per day.
- **Secrets never reach logs or the cache**: keys are stripped from cache keys and log lines, and
  `httpx`'s own request logging (which prints full URLs) is kept at WARNING.
- **SDK:** the installed `anthropic` 0.76 has no typed `output_config`; batch request dicts pass
  it through unchanged (checked by serialising the body). Upgrade the SDK in M1's requirements.
- **Triage needs no reader profile**: "interesting" is judged field-neutrally, so the triage
  prompt carries nothing personal.

## Text extraction (spike S1, #2)

**Decision: arXiv HTML first, LaTeX source second, pypdf for PDFs.** Our own parser for the
LaTeXML HTML that arXiv publishes; the paper's LaTeX source when there is no HTML or the conversion
failed; pypdf with heading heuristics for PDF-only arXiv submissions and open-access journal PDFs;
abstract only otherwise. No ML PDF parser in the nightly job.

### What was compared
20 papers across fields (`backend/spikes/s1_extraction.py`; outputs gitignored). The set
includes very long maths papers (p04 312k characters, p05 610k), Nature- and PRL-style papers
with no section headings (p07, p09, p13), a PDF-only arXiv submission (p07), old arXiv ids
(math/0211159, cond-mat/0506438), two Nature-family journal PDFs and a bioRxiv preprint.

| Path | Available (of 20) | Intro found | Results recoverable | Conclusion found | Equations as LaTeX (median) | Captions (median) | End matter leaked | CPU s/paper (median / max) |
|---|---|---|---|---|---|---|---|---|
| arXiv HTML (own parser, bs4 + lxml) | 16 | 14 | 16 | 10 | 1365 | 14 | 0 | 0.8 / 10.6 |
| arXiv LaTeX source (in memory) | 16 | 14 | 16 | 10 | 1167 | 9 | 0 | 0.06 / 0.5 |
| pypdf (current eval stand-in) | 19 | 14 | 10 | 11 | 0 | 4 | 2 | 2.8 / 52 |
| PyMuPDF4LLM 2.2 (layout model) | 19 | 14 | 17 | 11 | 0 | 4 | 0 | 592 / 2288 |
| docling 2.156 (layout model, CPU) | not measured | | | | | | | |

"Results recoverable": a results heading, or a body section between introduction and conclusion
(physics papers name result sections by topic), or a full unheaded main text (Nature style).
"Conclusion found" is low for every path because maths papers have no conclusion section. CPU
times are from a 12-core laptop, not measured on the GitHub Actions runner (4 vCPU). The HTML path
needs about a second per paper, so 30 papers a night is trivial on any runner; the layout-model
parsers would be slower still on 4 vCPUs.

### Findings
- **arXiv HTML is the best input.** 16 of the 17 arXiv papers had it, old ids included (arXiv has
  back-filled HTML). Text is clean, every formula keeps its LaTeX in the `alttext` attribute
  (`$\Lambda=2.14\pm 0.02$`), figure captions come from `figcaption`, sections are explicit, and the
  bibliography is a separate element, so references never leak into the body. LaTeXML conversion
  errors were negligible: one `ltx_ERROR` in each of 2 papers, out of thousands of formulas.
- **Nature/PRL-style papers** have no `\section` for the main text (it sits before "Methods" or
  the supplement). The parser must keep text outside any section; the first version of the
  spike dropped it, which would have lost p09's and p13's whole main text.
- **LaTeX source** has the same coverage and structure and is 10× faster, but the text still holds
  raw TeX (`\%`, `\cite`, authors' own macros), which LaTeXML has already resolved in the HTML.
  Use it only as a fallback.
- **PDF-only arXiv submissions exist** (p07: no HTML, and its "source" is the PDF itself), so a
  PDF path is still needed, as it is for journal papers.
- **pypdf** is fast and licence-clean (BSD) but loses structure (results recoverable in 10 of 19),
  mangles subscripts and joins words (`andpthr`, `εd/εd+2`), and keeps no LaTeX. The heading
  heuristics in `eval/cards_eval.py` (`key_sections`) are the right companion for it.
- **PyMuPDF4LLM 2.x** finds structure well (17 of 19) but now runs an ML layout model by default:
  150–2,300 CPU-seconds per paper, too slow for a nightly batch on a 4-vCPU runner, and it is
  **AGPL** (may run on the server, never vendored). Plain PyMuPDF text without the layout model
  was not tested.
- **docling** needs a 1.7 GB environment (PyTorch) and was stopped by the machine for memory
  pressure before finishing a paper, so it has no numbers here. Given the size and the measured
  cost of the comparable PyMuPDF layout model, it is not a candidate for the nightly job.
- **bioRxiv** blocks scripted downloads (p12): such papers get abstract only, or the JATS XML route
  below when it exists.
- **Not tested, by design:** GROBID (Apache-2.0, but a Java service with ML models), marker (GPL
  code, model weights under a non-commercial licence), Nougat (slow, GPU).

### Section selection for the card (about 8k tokens)
- **Structured papers:** abstract, introduction, the sections between introduction and conclusion
  (the results, trimmed to fit), conclusion or discussion. Methods, appendices, acknowledgements
  and the bibliography are left out by element, not by text patterns.
- **Unheaded main text:** the whole unheaded body is the main text; take its start (context), its
  middle (results) and its end (discussion) within the budget. "Methods" stays out.
- **Maths papers:** the introduction usually states the main theorems; add the proof-sketch
  section when there is one ("A sketch of the proof" in p04), never the proofs.
- Equations stay inline as LaTeX for the card writer and for maths rendering (S3); captions are
  kept for the key-figure step.

### Licences
- Our HTML and LaTeX parsing: our own code on BeautifulSoup (MIT) and lxml (BSD).
- pypdf: BSD. PyMuPDF / PyMuPDF4LLM: AGPL (not used). docling: MIT (not used, cost).
- **PaperScroll is no longer MIT.** From version 0.6.0 it is source-available under the PolyForm
  Strict License (reading allowed; changing it or building on it is not). Only versions up to
  0.5.2 are MIT. The spike only read 0.5.2's `fulltext.py` for the approach (LaTeXML class names,
  `alttext`, JATS for PubMed Central and bioRxiv); no code was copied. `architecture-brief.md`
  still calls it MIT; see #2 for the correction.

### Open for M1
- Journal open-access papers via Unpaywall: PDF through pypdf; PubMed Central JATS XML when
  available (structured like the HTML route). Not measured in this spike.
- Check LaTeXML conversion quality per paper (`ltx_ERROR` count) and fall back to the LaTeX
  source above a threshold.

## Repo tooling: hard-rule hooks and CI (#29)

- **One script, three triggers.** `scripts/check_staged.py` uses only the standard library, so a
  hook never needs an install. The git hook, the Claude Code hook and CI all call it, so the
  three can't drift apart.
- **Its forbidden-path list repeats `.gitignore`'s "never commit" entries** on purpose:
  `.gitignore` is bypassed by `git add -f`. Add new never-commit paths to both.
- **Secret patterns:** known key formats, private-key blocks, and `*_API_KEY` / `*_TOKEN` /
  `*_SECRET` / `PASSWORD` set to a literal. The script never prints the matched text.
- **Prompt rule:** the PR description needs an `## Eval summary` heading followed by content. Any
  eval counts (the card eval, or the one named in the issue); the section says which.
- **Each commit is checked on its own** in CI, so a file added and then deleted later in the
  same PR is still caught: it would stay in the public history.
- **`data/` is anchored to the repo root** in both `.gitignore` and the check. App data lives
  there; a code package named `data` (the usual Android layer) must stay committable.
- **Python wrapper:** `scripts/check_staged.sh` picks `python3` or `python`, so the hooks work on
  Windows (Git Bash), macOS and Linux.
