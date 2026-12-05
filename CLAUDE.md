# frontier-feed: working guide for Claude Code

A personal Android app: an Instagram-style swipe feed of vetted, genuinely interesting
papers across tech, physics and maths, built for one reader's curiosity. Not a news
tracker, not a career tool. One user, phone only.

Read these before doing anything substantial:
- `docs/requirements.md`: what we're building and why (the source of truth)
- `docs/DECISIONS.md`: dated log of decisions; newest entries override older text anywhere
- `docs/architecture-brief.md`: components, settled choices, open choices, spikes
- `docs/design.md`: screens, card format, visual direction

## How to work (detail in `docs/how-we-work.md`; read it when picking up an issue)

For every issue:
1. **Understand:** read the issue, the linked docs and the code; restate the question being answered.
2. **Plan:** post a short plan on the issue (approach, files, check, estimated API cost and runs).
   Issues labelled `plan-review` wait for the product channel's approval; others start.
3. **Build and verify:** run the issue's check and iterate until it passes or the stop condition is hit.
4. **Fresh-eyes review:** a subagent reviews the diff against the issue and the requirements before the PR.
5. **Report:** in the standard format, with a `Status:` line, measured/estimated/opinion labels, and spend.

Experiments answer the issue's question, then stop. Method fixes are fine within budget; product
changes go to `needs-decision`. Budget per issue: up to $5 of API spend and 3 runs freely, up to
$10 with a note on the issue, beyond that ask; $30/month total for development. Libraries, APIs and licences: verify against the
source, never memory. Push back with evidence when something looks wrong.

## Roles and protocol

Product decisions are made in a separate product channel (a Claude chat with the owner)
and arrive here only through this repo. **You are the engineer.**

At the start of every session:
1. `git pull`
2. Read any `docs/DECISIONS.md` entries newer than your last session.
3. Check open issues labelled `from-product` (work to do) and `needs-decision` (blocked).

Rules:
- **Don't change product decisions.** If something in the plan is hard, expensive or wrong,
  open an issue labelled `needs-decision` with the problem, the options and your
  recommendation, then carry on with other work. Don't silently work around it.
- Anything marked **provisional** in the docs: build it behind a small interface so it's
  cheap to swap.
- Code-level choices (libraries, module structure, schema details) are yours. Record any
  that matter in `docs/implementation-plan.md`.

## Privacy: hard rule (public repo)

Never commit anything personal about the owner. In particular:
- The reader profile lives in `config/reader_profile.local.yaml` (gitignored). Only the
  generic `config/reader_profile.example.yaml` is committed.
- No app data (gestures, saves, ranker state), no API keys, no tokens, no server
  addresses. Secrets go in GitHub Secrets or on the server.
- No extracted paper text, no generated cards, no eval outputs. These are copyrighted or
  derived from copyrighted text and are gitignored.
- Docs and prompts refer to "the reader", never to a person, their background, employer,
  location or interests.

If unsure whether something is personal: don't commit it, ask.

## Repo layout

```
android/     Kotlin + Jetpack Compose app
backend/     Python nightly job: ingestion, extraction, triage, context, cards, checks, budget
prompts/     versioned LLM prompts (prompts are code)
eval/        card-quality eval: paper set, scripts; outputs gitignored
config/      example config; *.local.* files are gitignored
docs/        requirements, decisions, architecture brief, design, implementation plan
scripts/     repo tooling (bootstrap_github.sh)
```

## Workflow

- `main` is always working. One branch and one PR per issue; small PRs, one concern each.
- Commit messages: conventional commits (`feat:`, `fix:`, `docs:`, `chore:`, `test:`).
- Issues are the only task queue. Labels: `from-product`, `needs-decision`, `bug`, `eval`, `spike`.
- **Definition of done:** tests pass, CI green, `docs/requirements.md` still matches what was
  built (or a `needs-decision` issue explains why not), and an entry in `docs/DECISIONS.md`
  if the change touches the plan.
- Review your own diff before opening a PR. The owner merges.
- **You build everything (backend and Android).** The owner supervises and learns through PR
  review, so every PR description ends with a short **"What's new here"** note explaining any
  unfamiliar concept in the diff (Kotlin, Compose, Android, infra, an algorithm) in plain terms.

## Testing

- Backend: unit tests for parsing, merging duplicates, scoring; contract tests that every card
  matches the card JSON schema.
- Android: unit tests for feed logic (rotation, no-backlog expiry); a few UI tests for gestures.
- **Prompts are code.** Any PR that changes a **card** prompt in `prompts/` must run the card eval
  on the dev set and summarise results in the PR (citation/span-check pass rate, limit checks and
  judge results; see `requirements.md` §12). Held-out set only for lock decisions. Any other
  prompt (triage, concept picking, checks) runs the eval named in its issue, summarised in the PR.

## Milestones

- **M0 Card check:** done for v4/v5 (#1, #10, #13). Card quality continues via tests T1/T2 and
  prompt v7 (see `docs/architecture-brief.md`).
- **M1 Pipeline + bare feed:** nightly job (ingestion → extraction → triage → context → cards →
  checks) → private storage, plus a minimal Android feed so real cards are on the phone early.
  Simple ranking.
- **M2 Full app:** carousel, Saved, Explore, offline cache, prefetch, concept tracker.
- **M3 Ranking:** affinity model, rotation of field/type/source, exploration slots, decay, driven
  by real usage; knowledge map; live card-quality comparisons.
- **M4 Polish:** gesture tuning, figure handling, maths rendering, faithfulness edge cases.

Before M1 work starts: run the spikes and tests listed in `docs/architecture-brief.md` and write
`docs/implementation-plan.md`. The product channel reviews it against the requirements.

**Privacy for the nightly job:** it runs from a private repository; never print card text,
gestures, the reader profile or any personal data to logs, even there.

## First-time setup

- Labels, milestones and the initial issues (#1-#5) already exist. `scripts/bootstrap_github.sh`
  is only for recreating them.
- Eval: see the header of `eval/cards_eval.py`.

## What the product channel can and can't do on GitHub

It can push to branches, create and comment on issues, open, review and merge pull requests. It
cannot change repository settings, rulesets or Actions configuration; those go through the owner
(or you, on the owner's machine, when asked).

**Review and merge flow:** you open a PR → the owner reviews the diff with the product channel
(usually from a phone) → the product channel merges only after the owner explicitly approves in
that chat. Write PR descriptions for that reader: what changed, why, how it was tested, anything
the owner should look at closely.
