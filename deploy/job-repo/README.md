# The private job repo

The nightly job runs from a **private** GitHub repository (implementation plan section 2). It holds
only:
- the workflows in `.github/workflows/` (templates here, copied into it);
- `job-ref`, the commit of this public repo that the job runs;
- its GitHub Secrets;
- later, the private config files (`*.local.*`).

All code stays in this public repo. Alerts open issues in the private repo.

| Workflow | When | What |
|---|---|---|
| `submit.yml` | evening | starts tonight's night (`python -m frontier_feed.job submit`) |
| `collect.yml` | hourly through the night | advances open nights; publishes at the deadline |
| `watchdog.yml` | mid-morning | opens an issue if no run updated `cards/status.json` overnight |

The cron times are set in the private repo only. The templates ship with the schedule commented
out, so nothing runs on a timer until you choose the times.

**Bumping the code the job runs:** change `job-ref` to a new commit SHA of this repo's `main`, in a
one-line PR in the private repo. A bad merge on `main` therefore never breaks a night by itself.

---

## Set-up steps (owner)

Do them in order. **Never paste a secret into a chat, an issue or a file.** Secrets only go into
the GitHub Secrets form in step 5.

### 1. Create a Cloudflare account and enable R2
1. Sign up at dash.cloudflare.com (or sign in).
2. In the sidebar, open **R2 Object Storage**. Complete the checkout flow that adds R2 to the
   account. It may ask for a payment method even though the free tier covers this app's use.
   The job meters its own use and alerts at 50% of any free limit, so there's no silent bill.

### 2. Create the three buckets
In **R2 Object Storage → Create bucket**, three times:

| Bucket name | Location |
|---|---|
| `ff-cards` | Automatic |
| `ff-sync` | Automatic |
| `ff-job` | Automatic |

Leave the defaults otherwise: no jurisdiction, Standard storage class, no public access.

### 3. Create the private repo
On github.com: **New repository**.
- **Owner:** you.
- **Name:** your choice; tell the product channel the name (not a secret).
- **Visibility: Private.**
- Tick "Add a README".

### 4. Create the job's token
1. **R2 Object Storage → Overview**. Under **Account Details**, next to **API Tokens**, click
   **Manage**.
2. Click **Create Account API token**.
3. Fill in the form:
   - **Name:** `ff-job`.
   - **Permissions:** **Object Read & Write**.
   - **Specify bucket(s):** **Apply to specific buckets only**, then pick `ff-cards`, `ff-sync`
     and `ff-job`.
   - **TTL:** 1 year, if offered. In a year the token stops working. The runs then fail with an
     alert issue, and the fix is a new token (steps 4 and 5 again).
4. Create it. The next page shows the token's values **once**. Go straight on to step 5 with
   that page open:
   - **Access Key ID**: goes to secret `R2_ACCESS_KEY_ID`.
   - **Secret Access Key**: goes to secret `R2_SECRET_ACCESS_KEY`.
   - The **S3 endpoint**, `https://<ACCOUNT_ID>.r2.cloudflarestorage.com`: goes to secret
     `R2_ENDPOINT`. The Account ID is also shown on the R2 Overview page.


### 5. Add the three secrets
In the private repo: **Settings → Secrets and variables → Actions → New repository secret**, once
for each:

| Name | Value |
|---|---|
| `R2_ENDPOINT` | the S3 endpoint from step 4, e.g. `https://<ACCOUNT_ID>.r2.cloudflarestorage.com` |
| `R2_ACCESS_KEY_ID` | the Access Key ID from step 4 |
| `R2_SECRET_ACCESS_KEY` | the Secret Access Key from step 4 |

Then close the Cloudflare page from step 4. If a secret gets lost, create a new token and delete
the old one; nothing else changes.

### 6. Put the workflows and `job-ref` in the private repo
Either:
- tell the product channel, and the engineer pushes them from the owner's machine (they need the
  repo name only); or
- copy `deploy/job-repo/.github/workflows/*.yml` into the private repo's `.github/workflows/`, and
  add a file `job-ref` holding the **full 40-character** commit SHA of this repo's `main` to run.
  Lines starting with `#` are ignored; a run stops with a clear error if the SHA is missing.

### 7. Start the dry run
In the private repo, **Actions** tab:
1. **Nightly submit → Run workflow**.
2. About 20 minutes later, **Nightly collect → Run workflow**. It says "triage: done".
3. About 20 minutes after that, run **Nightly collect** again. It says "publish: done" and "night
   closed".

The night makes no LLM calls and costs nothing. Its run log goes in the PR.

After the dry run, the product channel and the owner choose the cron times and uncomment the
`schedule:` blocks, in the private repo only.

## Later: before the first real night

Not needed for dry runs. When the product channel switches the workflows from `--dry-run` to real
nights, two more repository secrets are needed (same form as step 5):

| Name | Value |
|---|---|
| `ANTHROPIC_API_KEY` | an API key from a Claude Console workspace with a monthly spend limit set |
| `OPENALEX_API_KEY` | a free OpenAlex key (openalex.org); it gives $1 a day of list calls |
| `SEMANTIC_SCHOLAR_API_KEY` | optional; the watch list's influential-citation refresh (#55) |

**Schedules:** the runs are started by the scheduler Worker (`scheduler/README.md`, DECISIONS
2026-12-16), not by GitHub's cron, which started them 11–16 hours late (#55). Crons are plain UTC.
Each workflow passes `FF_SCHEDULE` (the cron that fired: `github.event.schedule`, or the Worker's
`schedule` input) so every run logs how late it started, and a late submit raises an alert.


## Alerts reach you: one-time check (#56)

Alert issues are opened by `github-actions[bot]`. GitHub only notifies people **watching** a repo
about new issues, and on 2026-12-12 the owner's account wasn't watching the private repo, so the
first 16 alerts reached nobody (#55). From #56 every alert issue is **assigned to the repo owner**
and **mentions them** (`cc @<owner>`; the login is read from `GITHUB_REPOSITORY_OWNER` at run time).
GitHub's docs say being assigned or @mentioned subscribes you to that issue as a participant,
whatever your watch setting. Where the notification goes (web, email, GitHub Mobile) is your
notification settings' choice, so check it once:

1. **Notification settings.** github.com → your avatar → **Settings → Notifications**. Under
   **Subscriptions**, find the setting for conversations you participate in and @mentions, and
   make sure at least **Email** (or **GitHub Mobile**, if you use the app) is on for it. Under **Default notifications email**, check
   the address is one you read.
2. **Update the private repo** (or ask the engineer to, from your machine): copy this folder's
   `watchdog.yml` over the private repo's, and bump `job-ref` to a commit of `main` that includes
   #56. Without the new `job-ref`, alerts stay unassigned.
3. **Injected failure.** Private repo → **Actions → Watchdog → Run workflow**, tick
   **inject_failure**, run. The run fails on purpose and opens an issue titled
   "Nightly watchdog run failed (<date>)", assigned to you.
4. **Confirm** the notification arrived (email or the app) and say so on #56. Then run
   **Watchdog** once more without the tick: that run succeeds and closes the test issue.

**Limitation:** this works because the private repo is owned by your personal account. If it
were moved to an organization, `GITHUB_REPOSITORY_OWNER` would be the organization: the issue
can't be assigned to it (the job falls back to opening it without an assignee), and mentioning an
organization notifies no one. Watching the repo (below) would then be the only path.

Optional, belt and braces: **Watch → Custom → Issues** on the private repo notifies you of every
issue there, including any opened before #56.

## What the job writes

| Bucket | Keys |
|---|---|
| `ff-cards` | `bundles/YYYY-MM-DD.json` (validated against `schemas/card.schema.json`), `index.json`, `status.json` |
| `ff-job` | `nights/YYYY-MM-DD.json` (stage machine), `nights/YYYY-MM-DD/` (the night's working files), `ledger/YYYY-MM.json` (R2 operations, Actions minutes, model spend), `runlog/YYYY-MM.json`, `seen.json`, `watchlist/` |
| `ff-sync` | nothing yet (the phone writes here from M1b) |

Logs and issues hold counts, stage names and error classes only.
