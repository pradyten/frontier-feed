# How we work

How the three parties work together: the **owner**, the **product channel** (a Claude chat with
the owner) and **Claude Code** (the engineer). `CLAUDE.md` has the short version; this is the
detail. Read it when picking up an issue, running experiments, researching, or reporting.

---

## 1. Roles

| Who | Owns | Writes |
|---|---|---|
| Owner | Final say on everything; approves merges | Issue answers, labels, approvals |
| Product channel | Product decisions, issue specs, PR review against the requirements, merges after owner approval | `requirements.md`, `DECISIONS.md`, `design.md`, issues |
| Claude Code | Engineering: code, tests, evals, spikes, code-level choices | Code, `implementation-plan.md`, results reports, PRs |

- **Factual corrections** Claude Code finds in product docs (a wrong licence, a broken link, an
  outdated fact) go in a small PR labelled `docs-correction`.
- **Anything that changes a decision** goes in a `needs-decision` issue, never in a PR.
- **Pushing back is expected, in both directions.** If an issue, a doc or a decision looks wrong,
  say so with evidence and a recommendation instead of building it as written. Think
  independently; don't just execute.

## 2. How work flows

1. **Issue.** The product channel writes it in the issue format (§3).
2. **Plan.** Claude Code posts a short plan on the issue: the question restated, the approach,
   files touched, how it will be verified, estimated API cost and runs.
   - Small issues: post the plan and start.
   - Issues labelled **`plan-review`** (big, expensive, or architecture-shaping): wait for the
     product channel to approve the plan.
3. **Build and verify.** Run the issue's check (tests, build, eval) and iterate until it passes or
   the stop condition is reached.
4. **Fresh-eyes review.** Before opening the PR, a subagent with fresh context reviews the diff
   against the issue, `requirements.md` and this document.
5. **Report.** A results comment and/or PR in the report format (§7).
6. **Merge.** The owner approves in the product channel; the product channel merges.

**Status line:** the first line of every issue's latest Claude Code comment is
`Status: planned | in progress | blocked (reason) | done (PR #n)`.

One issue per session where possible. Clear context between unrelated issues.

## 3. Issue format (product channel)

```
Question:      what this issue must answer or deliver
Acceptance:    what "done" looks like, checkably
Check:         the test, build or eval that verifies it
Budget:        API spend and runs (default in §4 if not stated)
Stop when:     the condition that ends the work, even if more could be tried
Out of scope:  what not to touch or explore
Depends on:    issues/PRs that must land first
```

## 4. Budget (development stage)

Two separate costs:
- **Claude Code sessions** run on the owner's claude.ai subscription: no per-token bill, but they
  use plan limits. Avoid redundant reruns; use subagents for research so the main session stays focused.
- **Scripts that call the Anthropic API** (evals, judge, prototypes) are billed per token to the
  owner's API account. The budget below covers these.

**Flexible default per issue:**
- **Up to $5 of API spend and 3 runs** without asking. (Estimated: a dev-set card eval of 20
  papers with checks and judge costs about $2, so this covers two full runs plus small tests.)
- **Beyond that, up to $10 per issue:** allowed when each extra run is needed to answer the issue's
  question. Post a one-line note on the issue first (why, expected cost) and carry on without
  waiting.
- **Beyond $10, or any run that changes the product:** a `needs-decision` issue, then wait.
- **Total development spend across all issues: $30 per calendar month.** Reaching it pauses all
  API runs until the owner decides.
- An issue's own Budget line overrides the default.
- **Report:** every results report states the spend for that issue and the running development
  total (kept in a gitignored log).
- **Recommended:** use a separate API key or workspace for development, so evals never eat into the
  app's $25/month cap. Verify what the console supports before setting it up.

## 5. Scope and experiments

- **Every experiment must answer the issue's question. When the answer is clear, stop.**
- **Method fixes are fine within budget, explained in the report.** These are fixes that make the
  experiment measure what it should (e.g. T2 moving paper metadata into a citable document).
- **Product changes are not experiments.** Prompt principles, card format, scope, sources, ranking
  rules and budget rules change only through `needs-decision`. Experimental prompt variants live
  in `eval/variants/`; only locked versions go in `prompts/`.
- **One variable per comparison** unless the issue says otherwise. If two things changed, say so.
- **Out-of-scope ideas** go in an "Out of scope findings" section of the report. Never act on them
  in the same issue.

## 6. Research

- **Libraries, APIs, SDKs, CLIs:** official docs or Context7, never memory. Parameters, limits,
  prices and model names are checked against the source before use (an unverified API parameter
  once nearly slipped through).
- **Licences:** read the actual LICENSE file **at the version used**. Licences change between
  versions (PaperScroll moved from MIT to PolyForm Strict at 0.6.0). AGPL/GPL tools may run on the
  server but are never vendored into this MIT repo.
- **Papers and benchmarks:** primary sources (the paper, the repo, the benchmark) over blog summaries.
- **Forums, Reddit, GitHub issues:** good for real-world pitfalls and failure reports; always verify.
- **Cite sources** in the report: links, versions, dates.

## 7. Evidence and reporting

**Every claim is labelled:**
- **measured** (with n, cost, failures);
- **estimated** (with the assumption);
- **opinion** (with the reasoning).

**Negative and null results are reported plainly.** Never tune on the held-out set; never tune the
judge on old-standard labels.

**Results comment:**
1. `Status:` line
2. **Summary table first:** the question, the answer, the key numbers
3. What fails, with examples
4. Spend: this issue and the running total
5. Out of scope findings
6. Details

**PR description:**
- **What changed**
- **Why** (link the issue)
- **How it was tested**
- **Look at closely:** what the owner should check
- **What's new here:** unfamiliar concepts in the diff, explained in plain terms for the owner

Write for a reader on a phone: short paragraphs, tables over prose, no walls of logs.

## 8. Decision boundaries (examples)

| Claude Code decides | Needs `needs-decision` |
|---|---|
| Library choice within the brief's options, module layout, schema details | Changing a component's design in `architecture-brief.md` |
| Parser fallback order details, retries, caching | Adding or dropping a source or a lane |
| Test strategy, CI layout | Card format, prompt principles, concept rules |
| Fixing the experiment's method within budget | Budget rules, the $25 app cap, models used |
| Wording of eval tooling output | Anything that touches privacy or what's committed |

When unsure, it's a `needs-decision`.

## 9. Hard rules (enforced by hooks where possible)

- Never commit personal data, app data, API keys, extracted paper text, generated cards or eval
  outputs (see `CLAUDE.md` privacy rules).
- Never print card text, gestures or the reader profile to logs.
- A `prompts/` change ships only with an eval summary (card prompts: the card eval; other
  prompts: the eval named in their issue).

**Enforcement (#29).** A single script, `scripts/check_staged.py`, holds the rules. It blocks:
- files that must never be committed, even when added with `git add -f`;
- added lines that look like secrets;
- on a PR, a change to `prompts/*.txt` without an `## Eval summary` section in the description.

It runs in three places:

| Where | Covers | Set-up |
|---|---|---|
| Git pre-commit hook (`.githooks/pre-commit`) | Every local commit, by anyone | Once per clone: `git config core.hooksPath .githooks` |
| Claude Code hook (`.claude/settings.json`, before `git commit`) | Claude Code sessions. Also blocks `--no-verify` / `-n`. When the command stages files itself (`git add … && git commit`, `commit -a`), it checks everything those could pick up | None; Claude Code may ask to approve the project's hooks once |
| CI: `hard-rules.yml` | Every commit a PR or a push to main adds, one by one, including changes made on the web or a phone. On PRs, also the eval-summary rule | Actions enabled on the repo (owner) |
| CI: `ci.yml` | Backend tests on every PR and every push to main | Actions enabled on the repo (owner) |

The log rule (no card text, gestures or reader profile in logs) can't be checked mechanically. It
stays a review item.
