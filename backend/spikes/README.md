# Spikes

One-off experiment runners. Their outputs live in `data/` (gitignored); only code and settings are
committed.

## S5 runbook (#35): run on the owner's laptop

S5 needs Semantic Scholar, which the cloud workspace can't reach. Everything below runs in a
terminal on the laptop. Commands are given for **Windows PowerShell**, **Windows cmd** and
**macOS/Linux**; run one line at a time. Keys are read from the terminal's environment only and
are never written anywhere.

**Keep the laptop awake** for the long phases: plug it in and turn off sleep while it runs
(Windows: Settings > System > Power > Screen and sleep > "Never" when plugged in; macOS: start the
command with `caffeinate -i`). Closing the lid usually sleeps it. If it does sleep, run the same
phase again: everything is resumable.

### 1. Install (once)

Open a terminal in the folder where you keep code.

```
git clone https://github.com/pradyten/frontier-feed
cd frontier-feed
```
(Already cloned: `cd frontier-feed`, then `git pull`.)

Create and activate a virtual environment:

| | Command |
|---|---|
| PowerShell | `py -m venv .venv` (or `python -m venv .venv`), then `.venv\Scripts\Activate.ps1`. If PowerShell refuses to run the script, first run `Set-ExecutionPolicy -Scope Process RemoteSigned`, then activate again |
| cmd | `py -m venv .venv`, then `.venv\Scripts\activate.bat` |
| macOS/Linux | `python3 -m venv .venv`, then `source .venv/bin/activate` |

Then, on every system:

```
pip install -e "backend[dev]"
cd backend
python -m pytest -q tests -k s5
```
All tests should pass. **Stay in `backend` for everything below.**

### 2. Set the keys for this terminal session

| | Command (one per key) |
|---|---|
| PowerShell | `$env:ANTHROPIC_API_KEY="..."` |
| cmd | `set ANTHROPIC_API_KEY=...` (no quotes, no spaces around `=`) |
| macOS/Linux | `export ANTHROPIC_API_KEY=...` |

Keys:
- `ANTHROPIC_API_KEY`: the development key, not the nightly job's.
- `OPENALEX_API_KEY`
- `SEMANTIC_SCHOLAR_API_KEY`
- `OPENREVIEW_USERNAME` and `OPENREVIEW_PASSWORD` (optional): ICLR 2027 reviews. OpenReview serves
  notes only to logged-in requests, and an account with two-factor login can't be used from a
  script. Without them the judge uses curated picks only.
- `CROSSREF_MAILTO` (optional): Crossref's polite pool.

They last until the terminal closes; a new terminal needs them again. Don't put them in a file
inside the repo.

### 3. Preflight (free, about 1 minute)

```
python -m spikes.s5 --phase preflight
```
Every line should say `ok`. It also records whether ICLR 2027 reviews are public; if not, the
judge uses curated picks only, as approved. Fix any `FAIL` before going on.

### 4. Cost estimate and dry run (free)

```
python -m spikes.s5 --phase estimate
python -m spikes.s5 --phase all --dry-run
```
The first prints the cost table (about $6, estimated). The second shows what each paid phase
would send, with no network or API call.

### 5. Full run

Run the phases in order, one command at a time. Each can be stopped (Ctrl-C) and run again:
fetched pages are cached in `data/s5/cache`, finished steps are skipped, a running batch is
re-attached, and a batch interrupted while it was being sent is found again, never paid twice.

```
python -m spikes.s5 --phase fetch
python -m spikes.s5 --phase filter
python -m spikes.s5 --phase signals
python -m spikes.s5 --phase triage
python -m spikes.s5 --phase probe
python -m spikes.s5 --phase judge
python -m spikes.s5 --phase backtest
python -m spikes.s5 --phase report
```

| Phase | Time (est.) | Cost (est.) |
|---|---|---|
| fetch | 2-3 h | free (OpenAlex about $0.3 of the free $1/day) |
| filter (junk filter) | 30-60 min | $1.4-1.8 |
| signals | 2-3 h | free |
| triage | 30-60 min | $0.7-1.2 |
| probe | 10-30 min | $0.05 |
| judge (J1-J4 + venue ablation) | 1-2 h | about $3 |
| backtest | about 5 min | free |
| report | seconds | free |

Or run `python -m spikes.s5 --phase all` for everything in one go (it stops at the first failure).

**Expected:** about $6 of API spend (estimated) and 6-10 hours, mostly unattended waiting on
rate limits and batches. It can be spread over several days. Disk: 1-2 GB in `data/s5/`.

### Stops and what to do

| Message | Meaning | Do |
|---|---|---|
| `*** S5 spend reached $5 ...` | the plan's note point | tell the product channel (a note goes on #35); the run carries on |
| `HARD STOP: ...` (exit 2) | the next batch could pass $9.5 (or, close to it, its worst case could) | stop; run `--phase backtest` and `--phase report` on what's measured |
| `PAUSED: OpenAlex usage today ...` (exit 3) | the key's OpenAlex usage today reached $0.8 | run the same phase again tomorrow |
| `... match an interrupted submission ... Console` | a batch was being sent when the run stopped, and the run can't tell which batch it became | follow the message: check Claude Console > Batches, then edit the state file it names |
| `FAIL` in preflight | a host or key problem | fix it and run preflight again |

`--max-usd 5` lowers the hard stop for a cautious first pass; it can never raise it above $9.5.

The $30 monthly development cap is checked against this laptop's spend log
(`data/dev_spend.jsonl`) only: spend from other machines isn't seen. OpenAlex's daily stop reads
the key's usage from OpenAlex itself at the start of each phase, so other use of the same key
counts.

**Sonnet re-run (only if the report says so).** The plan allows one Sonnet re-run when every Haiku
setup's AUC CI includes 0.5; the command refuses otherwise. It runs the single-score setup:

```
python -m spikes.s5 --phase judge --setup J2 --model claude-sonnet-5-5
python -m spikes.s5 --phase backtest
python -m spikes.s5 --phase report
```
About $1.5-2.6 (estimated; at most $2.6 even if every answer runs to its token cap). It is capped
at $3.5 on top of what's already spent.

### Afterwards

Share `../data/s5/report.md` (the `data` folder sits next to `backend`) with the engineer (aggregates only: no titles, abstracts or ids). Never
commit anything under `data/`.
