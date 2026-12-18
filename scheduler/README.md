# Scheduler: starting the nightly runs on time

GitHub's own `schedule:` cron started the nightly runs 11–16 hours late and fired about 1 in 9
collect runs (measured on real nights from Dec 12, #55). The decision of 2026-12-16 moves the
schedule to a **Cloudflare Worker with Cron Triggers**. At each scheduled time the Worker calls
GitHub's `workflow_dispatch` API, which starts the workflow in the private job repo right away.

```
Cloudflare Cron Trigger ──> Worker (src/index.js) ──POST .../actions/workflows/<file>/dispatches──> private job repo
```

- **What it can do:** start workflows in one repository. Its token has only *Actions: read and
  write* on the private job repo. It can't read code, secrets or issues.
- **What lives where:** the code is here. The cron times, the private repo's name and the token
  live only in Cloudflare (the dashboard, or a gitignored `wrangler.toml`). Nothing about the
  schedule is committed.
- **Logs:** workflow file names and HTTP status codes only.
- **Failures:** anything other than a 2xx answer (GitHub sends 204) is a failure. 5xx, 429,
  network errors and attempts that take over 20 s are retried twice (after 5 s and 30 s); 4xx is
  not retried. A failed dispatch marks the invocation
  as failed in the Worker's **Cron Events**, and the morning watchdog opens an issue if no night
  was published.
- **Cost: $0 on the Workers Free plan.** The free plan allows 5 Cron Triggers per account,
  10 ms CPU per invocation and 50 subrequests per invocation (Cloudflare "Workers limits", checked
  2026-12-16). This Worker uses 3 crons and 1–3 subrequests per invocation. Its CPU time is a few
  milliseconds, because waiting on GitHub doesn't count as CPU.

## Configuration

| Name | Kind | Value |
|---|---|---|
| `GH_TOKEN` | **secret** | the fine-grained token from step 1 |
| `GH_REPO` | variable | `owner/name` of the private job repo |
| `GH_REF` | variable | branch the workflows run from; default `main` |
| `JOBS` | variable | JSON: each cron, spelled exactly as in the Cron Triggers, mapped to a workflow file (or a list of files) |

Example `JOBS`. These are **placeholder crons; replace every one** with the real UTC times:
```json
{"0 0 * * *": "submit.yml", "1 0 * * *": "collect.yml", "2 0 * * *": "watchdog.yml"}
```
Cron Triggers run on **UTC**. Use the same UTC crons the private workflows use today.
A cron that fires without a `JOBS` entry fails loudly. Check that spelling and spacing match
exactly.

## Owner set-up

**Order matters.** Step 0 goes in first. Until it does, GitHub rejects every dispatch with HTTP
422, because the Worker sends a `schedule` input that the private workflows don't define yet.

### 0. Update the private repo's workflows from the templates
The templates in `deploy/job-repo/.github/workflows/` (`submit.yml`, `collect.yml`,
`watchdog.yml`) define the `schedule` input under `workflow_dispatch` and pass it on as
`FF_SCHEDULE: ${{ github.event.schedule || inputs.schedule }}`, so late starts are still measured.
**All three need it, the watchdog included**, because the Worker sends the input to every
workflow it starts. Copy those two changes into the private repo's three workflow files, keeping
their `schedule:` blocks for now (step 4), and merge.

### 1. Create the GitHub token
github.com → profile picture → **Settings → Developer settings → Personal access tokens →
Fine-grained tokens → Generate new token**.
- **Token name:** `ff-scheduler`.
- **Expiration:** pick one, for example 1 year (custom date). Don't choose "no expiration". Put
  a reminder in your calendar a week before it runs out. When a token expires, the dispatches fail with HTTP 401 and the
  watchdog raises an issue the next morning.
- **Resource owner:** you.
- **Repository access:** **Only select repositories** → the private job repo only.
- **Permissions → Repository permissions → Actions: Read and write.** Leave everything else at
  "No access". (Metadata: read-only is added automatically.)
- **Generate token.** It's shown once. Go straight to step 2 with the page open, and never paste
  it into a chat, issue or file.

### 2. Create the Worker and set its configuration
You can do this from the dashboard (recommended: nothing to install) or with Wrangler. **Pick one
and stick to it.** A `wrangler deploy` replaces the Cron Triggers set in the dashboard.

**A. Dashboard (no install)**
1. dash.cloudflare.com (the account that already has R2) → **Workers & Pages → Create** → start
   from the "Hello World" Worker. Name it `ff-scheduler` and deploy it.
2. **Edit code**: replace everything with the contents of `scheduler/src/index.js` from this
   repo, then **Deploy**.
3. **Settings → Variables and Secrets → Add**:
   - `GH_TOKEN`, type **Secret**: the token from step 1.
   - `GH_REPO`, type Text: `owner/name` of the private job repo.
   - `JOBS`, type Text: the JSON map (see Configuration above), with your real crons.
   - (`GH_REF` only if not `main`.)
   Then **Deploy**.
4. **Settings → Triggers → Cron Triggers → Add**: one cron per line of `JOBS`, spelled exactly
   the same.
5. Optional: **Settings → Domains & Routes** → turn off the `workers.dev` URL. The Worker has no
   web handler, so it does nothing there anyway.

**B. Wrangler (from a computer with Node 18 or newer)**
```
cd scheduler
copy wrangler.example.toml wrangler.toml      # Windows; cp on macOS/Linux. Gitignored.
# edit wrangler.toml: real crons in [triggers] and JOBS, GH_REPO
npx wrangler login
npx wrangler secret put GH_TOKEN              # first: paste the token when asked
npx wrangler deploy
```

New Cron Triggers can take up to 15 minutes to reach Cloudflare's network. Invocations can be
missed until then.

### 3. Check it on the next scheduled time
- Cloudflare: **Worker → Settings → Triggers → Cron Events** (or Logs) shows
  `dispatch submit.yml: HTTP 204, attempt 1`.
- GitHub: the private repo's **Actions** tab shows the run with the event `workflow_dispatch`.
  Its log line `started at least N min after its schedule` gives the real delay. Expect a minute
  or two.

### 4. Then remove GitHub's own cron (recommended)
Keep the `schedule:` blocks for 1–2 nights while checking step 3. After that, remove them from
**submit** and **collect**:
- GitHub's runs arrive 11–16 hours late. A late submit finds tonight's night already open and
  does nothing, but it still costs a few Actions minutes. It also opens a false "submit started
  late" issue.
- Late collect runs during the day are harmless, but they waste minutes. A concurrency group only
  keeps runs of the same workflow apart, so a late collect can overlap a submit. That is safe:
  nights are saved with conditional puts, batch submission is claimed once, and the arXiv harvest
  holds a per-night lease.

**Keep GitHub's cron on the watchdog** as an independent fallback. If Cloudflare or the token
fails, nothing starts the night. The watchdog, started by GitHub even if late, still opens "No
night published" the same day. Duplicate watchdog runs are harmless: it raises each issue once,
by title.

## Tests
```
cd scheduler
npm test          # plain `node --test`, no packages
```
CI runs them on every PR (`.github/workflows/ci.yml`, job `scheduler`).
