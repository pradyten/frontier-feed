# Spikes

One-off experiment runners. Their outputs live in `data/` (gitignored); only code and settings are
committed.

## S5 runbook (#35): run on the owner's laptop

S5 needs Semantic Scholar, which the cloud workspace can't reach. Everything below runs from a
terminal on the laptop. Nothing is printed except counts; keys are read from the environment and
never written anywhere.

### 1. Install (once)

```bash
git clone https://github.com/pradyten/frontier-feed && cd frontier-feed   # or: git pull
git checkout main                         # after the S5 PR is merged
python3 -m venv .venv && source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -e "backend[dev]"
cd backend && python -m pytest -q tests/test_s5_*.py      # should all pass
```

### 2. Set the keys for this terminal session

```bash
export ANTHROPIC_API_KEY=...            # the development key, not the nightly job's
export OPENALEX_API_KEY=...
export SEMANTIC_SCHOLAR_API_KEY=...
export OPENREVIEW_USERNAME=...          # optional: ICLR 2027 reviews (OpenReview serves notes
export OPENREVIEW_PASSWORD=...          #   only to logged-in requests). Without them: curated only
export CROSSREF_MAILTO=...              # optional: Crossref's polite pool
```

(Windows PowerShell: `$env:ANTHROPIC_API_KEY="..."`.) Don't put them in a file inside the repo.

### 3. Preflight (free, ~1 minute)

```bash
cd backend
python -m spikes.s5 --phase preflight
```

Every line should say `ok`. It also records whether ICLR 2027 reviews are public; if not, the
judge falls back to curated picks only (approved plan). Fix any `FAIL` before going on.

### 4. Cost estimate and dry run (free)

```bash
python -m spikes.s5 --phase estimate        # the plan's cost table, from config (~$6)
python -m spikes.s5 --phase all --dry-run   # what each paid phase would send; no network, no API
```

### 5. Full run

Run the phases in order. Each can be stopped (Ctrl-C) and re-run: fetched pages are cached in
`data/s5/cache`, finished steps are skipped, and a running batch is re-attached, never paid twice.

```bash
python -m spikes.s5 --phase fetch      # ~2-3 h, free (OpenAlex ~$0.3 of the free $1/day)
python -m spikes.s5 --phase filter     # junk filter, ~$1.4-1.8, batch ~30-60 min
python -m spikes.s5 --phase signals    # ~2-3 h, free (S2 ~1 req/s, HF ~1.5 req/s)
python -m spikes.s5 --phase triage     # ~$0.7-1.2
python -m spikes.s5 --phase probe      # ~$0.05
python -m spikes.s5 --phase judge      # J1-J4 + venue ablation, ~$3
python -m spikes.s5 --phase backtest   # no network, ~5 min
python -m spikes.s5 --phase report     # writes data/s5/report.md
```

Or `python -m spikes.s5 --phase all` for everything in one go (it stops at the first failure).

**Expected:** about $6 of API spend (estimated), 6-10 hours wall time, mostly unattended waiting
on rate limits and batches; can be spread over several days. Disk: ~1-2 GB in `data/s5/`.

### Stops and what to do

| Message | Meaning | Do |
|---|---|---|
| `*** S5 spend reached $5 ...` | the plan's note point | tell the engineer/product channel; a note goes on #35; the run carries on |
| `HARD STOP: ...` (exit 2) | the next batch could pass $9.5 | stop; report what's measured (`--phase backtest`, `--phase report`) |
| `PAUSED: OpenAlex usage today ...` (exit 3) | today's OpenAlex usage reached $0.8 | re-run the same phase tomorrow |
| `FAIL` in preflight | a host or key problem | fix it, re-run preflight |

`--max-usd 5` lowers the hard stop for a cautious first pass (it can never raise it above $9.5).
The Sonnet re-run is only allowed when the report says every Haiku setup's AUC CI includes 0.5:
`python -m spikes.s5 --phase judge --setup J2,J3 --model claude-sonnet-5-5` (≤ $3.5), then `--phase backtest` and `--phase report` again.

### Afterwards

Share `data/s5/report.md` with the engineer (aggregates only: no titles, abstracts or ids). Never
commit anything under `data/`.
