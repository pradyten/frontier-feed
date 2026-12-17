"""Spike S5 (#35): shared plumbing. Config, paths, the HTTP client, the spend guard and the
Batch API runner.

Spend guard (plan "Stop when"): every batch's cost is estimated before it is sent. No batch is
submitted when measured spend + estimates of batches still running + this batch's estimate would
pass `budget.max_usd` ($9.5). At `budget.note_usd` ($5) it prints a notice to post a note on #35
and carries on. Measured spend (from each result's usage) goes to data/s5/spend.json and to the
shared development log data/dev_spend.jsonl. The Anthropic client is the night's BatchOnlyClient:
it exposes the Message Batches API and nothing else, so no call can go to the full-price API.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from frontier_feed import config as cfgmod                                   # noqa: E402
from frontier_feed import store, triage                                       # noqa: E402
from frontier_feed.http import Http                                           # noqa: E402

log = logging.getLogger("s5")
ROOT = cfgmod.ROOT
S5_CONFIG = ROOT / "config" / "s5.yaml"
OUT = cfgmod.DATA / "s5"                 # gitignored (/data/)
CACHE = OUT / "cache"
DEV_SPEND_LOG = cfgmod.DATA / "dev_spend.jsonl"


class BudgetExceeded(RuntimeError):
    pass


class OpenAlexDailyStop(RuntimeError):
    pass


def load_s5(path: Path = S5_CONFIG) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def load_pipeline() -> dict:
    return cfgmod.load()


def http(s5: dict, offline: bool = False, cache_dir: Path | None = CACHE) -> Http:
    return Http(cache_dir=cache_dir, min_interval=dict(s5["intervals"]), offline=offline)


def out(*parts: str) -> Path:
    p = OUT.joinpath(*parts)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


# ---- prices and estimates ---------------------------------------------------------------------
def batch_price(model: str, pipeline: dict) -> dict:
    """USD per million tokens at Batch API price: config `prices.<model>` is already the batch
    price; otherwise half of `prices.<model>-list` (Batch API = 50% of list, config comment)."""
    p = pipeline["prices"]
    if model in p:
        return p[model]
    lst = p[model + "-list"]
    return {"input": lst["input"] / 2, "output": lst["output"] / 2}


def usage_cost(usage: dict, model: str, pipeline: dict) -> float:
    pr = batch_price(model, pipeline)
    return (usage.get("input_tokens", 0) * pr["input"] + usage.get("output_tokens", 0) * pr["output"]) / 1e6


def estimate_requests(reqs: list[dict], kind: str, s5: dict, pipeline: dict, calibration: dict | None = None) -> float:
    """Cost estimate for requests not yet run. Before any batch of this kind has run: system + user
    characters / chars_per_token for input and `est_output_tokens[kind]` for output. After one has:
    the measured cost per request of that kind x `calibration_margin`, or the heuristic if higher."""
    b = s5["budget"]
    total = 0.0
    for r in reqs:
        p = r["params"]
        chars = len(p.get("system") or "") + sum(len(m["content"]) for m in p["messages"])
        out_tok = min(b["est_output_tokens"][kind], p.get("max_tokens") or b["est_output_tokens"][kind])
        usage = {"input_tokens": chars / b["chars_per_token"], "output_tokens": out_tok}
        total += usage_cost(usage, p["model"], pipeline)
    cal = (calibration or {}).get(kind)
    if cal and cal.get("n"):
        total = max(total, len(reqs) * cal["usd"] / cal["n"] * b["calibration_margin"])
    return total


def worst_case(reqs: list[dict], s5: dict, pipeline: dict) -> float:
    """Every request uses its whole max_tokens for output (thinking counts against it)."""
    b = s5["budget"]
    total = 0.0
    for r in reqs:
        p = r["params"]
        chars = len(p.get("system") or "") + sum(len(m["content"]) for m in p["messages"])
        total += usage_cost({"input_tokens": chars / b["chars_per_token"], "output_tokens": p["max_tokens"]},
                            p["model"], pipeline)
    return total


# ---- spend ledger -------------------------------------------------------------------------------
class Spend:
    """data/s5/spend.json: {"batches": {id: {"usd", "what", "day"}}, "pending": {id or marker: est},
    "per_request": {kind: {"usd", "n"}}}. Pending covers batches running and submissions whose
    outcome is unknown (an interrupt during create): both count against the hard stop."""

    def __init__(self, s5: dict, path: Path | None = None):
        self.s5 = s5
        self.path = path or out("spend.json")
        self.data = store.load(self.path, {"batches": {}, "pending": {}})
        self.data.setdefault("per_request", {})

    @property
    def measured(self) -> float:
        return round(sum(b["usd"] for b in self.data["batches"].values()), 4)

    @property
    def pending(self) -> float:
        return round(sum(self.data["pending"].values()), 4)

    def check(self, estimate: float, what: str, worst: float | None = None) -> None:
        """Raise BudgetExceeded if this batch could take spend past the hard stop. Near the stop
        (less than `near_cap_usd` left after the estimate), the worst case must fit too."""
        b = self.s5["budget"]
        base = self.measured + self.pending
        after = base + estimate
        if after > b["max_usd"]:
            raise BudgetExceeded(
                f"{what}: measured ${self.measured:.2f} + running/unresolved ${self.pending:.2f} + this batch "
                f"~${estimate:.2f} = ${after:.2f} > hard stop ${b['max_usd']:.2f}. Stop and report (plan).")
        if worst is not None and b["max_usd"] - after < b["near_cap_usd"] and base + worst > b["max_usd"]:
            raise BudgetExceeded(
                f"{what}: near the hard stop, this batch's worst case (every request at max_tokens) "
                f"${worst:.2f} could take spend to ${base + worst:.2f} > ${b['max_usd']:.2f}. Stop and report.")
        month = month_dev_spend()
        if month + self.pending + estimate > b["monthly_dev_cap_usd"]:
            raise BudgetExceeded(f"{what}: this month's development spend in this machine's log would pass "
                                 f"${b['monthly_dev_cap_usd']:.0f} (how-we-work §4). Ask the owner.")

    def submitted(self, batch_id: str, estimate: float) -> None:
        self.data["pending"][batch_id] = round(estimate, 4)
        self._save()

    def move_pending(self, old: str, new: str | None) -> None:
        """A submission marker resolved to a batch id (or to nothing: never created)."""
        est = self.data["pending"].pop(old, 0.0)
        if new:
            self.data["pending"][new] = est
        self._save()

    def clear_orphans(self, active: set[str]) -> None:
        """Drop pending estimates of submission markers no state file holds any more (resolved, or
        removed by hand after checking the Console)."""
        stale = [k for k in self.data["pending"] if k.startswith("submitting:") and k not in active]
        for k in stale:
            self.data["pending"].pop(k)
        if stale:
            self._save()

    def calibrate(self, kind: str, usd: float, n: int) -> None:
        c = self.data["per_request"].setdefault(kind, {"usd": 0.0, "n": 0})
        c["usd"], c["n"] = round(c["usd"] + usd, 6), c["n"] + n
        self._save()

    def collected(self, batch_id: str, usd: float, what: str) -> None:
        if batch_id in self.data["batches"]:
            return                                  # never booked twice
        before = self.measured
        self.data["batches"][batch_id] = {"usd": round(usd, 4), "what": what, "day": date.today().isoformat()}
        self.data["pending"].pop(batch_id, None)
        self._save()
        total = store.append_spend(DEV_SPEND_LOG, self.s5["issue"], usd, f"S5 {what} batch {batch_id[-6:]}")
        note = self.s5["budget"]["note_usd"]
        if before < note <= self.measured:
            print(f"\n*** S5 spend reached ${self.measured:.2f} (>= ${note:.0f}). Post the budget note on "
                  f"issue #{self.s5['issue']} (plan: note at ${note:.0f}, hard stop "
                  f"${self.s5['budget']['max_usd']}), then carry on. ***\n", flush=True)
            store.dump(out("NOTE_DUE.json"), {"spend": self.measured, "at": date.today().isoformat()})
        log.info("S5 spend $%.4f (this batch $%.4f); dev log total $%.2f", self.measured, usd, total)

    def _save(self):
        store.dump(self.path, self.data)


def month_dev_spend(today: date | None = None) -> float:
    today = today or date.today()
    m = today.isoformat()[:7]
    return sum(r["usd"] for r in store.iter_jsonl(DEV_SPEND_LOG) if str(r.get("date", "")).startswith(m))


# ---- batch runner -------------------------------------------------------------------------------
def anthropic_client():
    """The night's batch-only client, plus `no_retry_batches` for create: the SDK retries a failed
    request twice by default (connection errors, timeouts, 429, 5xx), so a create whose response was
    lost could be sent again and make a second, untracked batch. With max_retries=0 a failed create
    raises instead, and the submitting marker / reconcile path settles it (SDK docs: per-request
    `with_options(max_retries=0)`)."""
    import anthropic
    from frontier_feed.night import BatchOnlyClient
    base = anthropic.Anthropic()
    c = BatchOnlyClient(base)
    c.no_retry_batches = base.with_options(max_retries=0).messages.batches
    return c


class BatchUnresolved(RuntimeError):
    pass


def active_markers() -> set[str]:
    """Submission markers in every batch state file (all phases share the spend ledger)."""
    act = set()
    d = OUT / "batches"
    if d.exists():
        for f in d.glob("*.state.json"):
            act |= {m["marker"] for m in (store.load(f, {}) or {}).get("submitting", [])}
    return act


def fingerprint(chunk: list[dict]) -> str:
    return hashlib.sha256("\n".join(sorted(r["custom_id"] for r in chunk)).encode()).hexdigest()[:24]


def _created(b) -> datetime | None:
    c = getattr(b, "created_at", None)
    if isinstance(c, str):
        c = datetime.fromisoformat(c.replace("Z", "+00:00"))
    return c


def _total(b) -> int:
    rc = getattr(b, "request_counts", None)
    if rc is None:
        return -1
    return sum(int(getattr(rc, k, 0) or 0) for k in ("processing", "succeeded", "errored", "canceled", "expired"))


def reconcile(client, marker: dict, window_s: int = 900, skew_s: int = 600, known: set | None = None) -> str | None:
    """Find the batch an interrupted submission may have created: created between `skew_s` before
    the marker's time (the laptop clock may run fast) and `window_s` + `skew_s` after it, with the same
    number of requests, and not a batch this run already knows. If several match, the one whose
    results (when ended) carry this submission's first custom_id. Returns its id, None when no batch
    matches (create never reached the API), or raises BatchUnresolved when it can't tell.
    `batches.list` returns the most recently created first (SDK docstring), so the scan stops at
    the first batch older than the window."""
    at = datetime.fromisoformat(marker["at"])
    known = known or set()
    cands = []
    try:
        for b in client.messages.batches.list(limit=100):
            c = _created(b)
            if c is None:
                continue
            if c < at - timedelta(seconds=skew_s):
                break
            if (c <= at + timedelta(seconds=window_s + skew_s) and _total(b) == marker["n"]
                    and b.id not in known):
                cands.append(b)
    except BatchUnresolved:
        raise
    except Exception as e:                              # noqa: BLE001
        raise BatchUnresolved(f"could not list batches ({type(e).__name__})") from e
    if not cands:
        return None
    if len(cands) == 1:
        return cands[0].id
    sure = []
    for b in cands:                                     # several: only an ended batch's ids can tell
        if getattr(b, "processing_status", "") == "ended":
            ids = {r.custom_id for r in client.messages.batches.results(b.id)}
            if marker["first_id"] in ids:
                sure.append(b)
    if len(sure) == 1:
        return sure[0].id
    raise BatchUnresolved(f"{len(cands)} batches match an interrupted submission")


def run_batches(name: str, reqs: list[dict], kind: str, s5: dict, pipeline: dict, *,
                dry_run: bool = False, client=None, poll_s: int = 60) -> dict[str, dict]:
    """Run `reqs` through the Batch API, resumably. Results go to data/s5/batches/<name>.jsonl as
    {"id", "text", "usage", "err"}; a re-run skips ids already collected and re-attaches to batches
    still running (state in <name>.state.json), so a stopped laptop run never pays twice.

    Before each create, a "submitting" marker (fingerprint, request count, time) is written to the
    state file and its estimate is booked as pending. If the run dies between create and saving the
    batch id, the next run reconciles the marker against `batches.list`; if that can't settle it,
    the run refuses (BatchUnresolved) and the marker's estimate keeps counting against the hard stop.
    Each request is submitted at most twice (a failed or missing item is retried once).
    Returns {custom_id: parsed JSON} for successes. dry_run: print counts and the estimate, call nothing."""
    res_path = out("batches", f"{name}.jsonl")
    state_path = out("batches", f"{name}.state.json")
    done = {r["id"]: r for r in store.iter_jsonl(res_path)}
    state = store.load(state_path, {"running": [], "attempts": {}})
    state.setdefault("submitting", [])
    spend = Spend(s5)
    todo = [r for r in reqs if r["custom_id"] not in done or done[r["custom_id"]].get("err")]
    est = estimate_requests(todo, kind, s5, pipeline, spend.data["per_request"])
    print(f"[{name}] {len(reqs)} requests, {len(reqs) - len(todo)} done, {len(todo)} to run; "
          f"estimated ${est:.2f} (estimated); spent so far ${spend.measured:.2f} (measured)", flush=True)
    if dry_run:
        return _parsed(done)
    client = client or anthropic_client()
    by_id = {r["custom_id"]: r for r in reqs}

    def save():
        store.dump(state_path, state)

    def collect(batch_id: str, what: str):
        while client.messages.batches.retrieve(batch_id).processing_status != "ended":
            time.sleep(poll_s)
        usd, rows = 0.0, []
        for rid, text, usage, err in triage.stream_results(client, batch_id):
            model = by_id[rid]["params"]["model"] if rid in by_id else s5["judge"]["model"]
            usd += usage_cost(usage, model, pipeline)
            rows.append({"id": rid, "text": text, "usage": usage, "err": err})
        store.append_jsonl(res_path, rows)
        for r in rows:
            done[r["id"]] = r
        if batch_id not in spend.data["batches"]:
            spend.calibrate(kind, usd, len(rows))
        spend.collected(batch_id, usd, what)

    spend.clear_orphans(active_markers())
    b = s5["budget"]
    for m in list(state["submitting"]):                # an interrupt during create
        known = set(spend.data["batches"]) | set(state["running"])
        try:
            bid = reconcile(client, m, b["reconcile_window_s"], b["reconcile_skew_s"], known)
        except BatchUnresolved as e:
            save()
            raise BatchUnresolved(
                f"[{name}] {e}. Open the Claude Console > Batches (workspace of this key), look for a batch "
                f"created around {m['at']} (UTC) with {m['n']} requests. If one exists, add its id to "
                f"'running' in {state_path}; either way delete that 'submitting' entry from the same file. "
                f"The next run then drops its estimate (key '{m['marker']}' under 'pending' in "
                f"{spend.path}) by itself; until then it (${m['estimate']:.2f}) counts against the hard stop.") from e
        state["submitting"].remove(m)
        spend.move_pending(m["marker"], bid)
        if bid:
            state["running"].append(bid)
            print(f"[{name}] recovered an interrupted submission: batch ...{bid[-6:]}", flush=True)
        save()

    for b in list(state["running"]):                   # re-attach first
        collect(b, name)
        state["running"].remove(b)
        save()

    step = s5["budget"]["max_batch_requests"]
    for _ in range(2):
        todo = [r for r in reqs if (r["custom_id"] not in done or done[r["custom_id"]].get("err"))
                and state["attempts"].get(r["custom_id"], 0) < 2]
        if not todo:
            break
        for i in range(0, len(todo), step):
            chunk = todo[i:i + step]
            e = estimate_requests(chunk, kind, s5, pipeline, spend.data["per_request"])
            spend.check(e, name, worst_case(chunk, s5, pipeline))
            fp = fingerprint(chunk)
            marker = {"marker": "submitting:" + fp, "fingerprint": fp, "n": len(chunk),
                      "first_id": chunk[0]["custom_id"], "at": datetime.now(timezone.utc).isoformat(),
                      "estimate": round(e, 4)}
            state["submitting"].append(marker)
            for r in chunk:
                state["attempts"][r["custom_id"]] = state["attempts"].get(r["custom_id"], 0) + 1
            spend.submitted(marker["marker"], e)
            save()
            creator = getattr(client, "no_retry_batches", None) or client.messages.batches
            bid = creator.create(requests=chunk).id          # no SDK retries: see anthropic_client
            state["submitting"].remove(marker)
            state["running"].append(bid)
            spend.move_pending(marker["marker"], bid)
            save()
            print(f"[{name}] batch ...{bid[-6:]}: {len(chunk)} requests, ~${e:.2f} (estimated)", flush=True)
            collect(bid, name)
            state["running"].remove(bid)
            save()
    return _parsed(done)


def _parsed(done: dict) -> dict[str, dict]:
    outp = {}
    for rid, r in done.items():
        if r.get("text") and not r.get("err"):
            try:
                outp[rid] = json.loads(r["text"])
            except ValueError:
                pass
    return outp


def env_present(name: str) -> bool:
    return bool(os.environ.get(name))


# Anthropic sign-in: an API key (laptop) or Workload Identity Federation (GitHub Actions, keyless).
# Names from platform.claude.com/docs/en/manage-claude/wif-providers/github-actions; the SDK
# (anthropic>=0.98) reads them itself in anthropic.Anthropic(). ANTHROPIC_WORKSPACE_ID is needed
# only when the federation rule covers several workspaces, so it is optional here.
WIF_REQUIRED = ("ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_ORGANIZATION_ID",
                "ANTHROPIC_SERVICE_ACCOUNT_ID", "ANTHROPIC_IDENTITY_TOKEN_FILE")
WIF_OPTIONAL = ("ANTHROPIC_WORKSPACE_ID",)


def anthropic_auth() -> tuple[str | None, str]:
    """(mode, problem): mode is "api key", "workload identity" or None, with the reason when None.
    Checks presence only (never reads or prints a value beyond the token file's existence); the
    sign-in itself is proven by preflight's free models.retrieve call. An API key wins when both
    are set, as in the SDK."""
    if env_present("ANTHROPIC_API_KEY"):
        return "api key", ""
    present = [k for k in WIF_REQUIRED + WIF_OPTIONAL if env_present(k)]
    if not present:
        return None, ("no Anthropic sign-in: set ANTHROPIC_API_KEY, or the workload identity "
                      "variables " + ", ".join(WIF_REQUIRED))
    missing = [k for k in WIF_REQUIRED if not env_present(k)]
    if missing:
        return None, "incomplete workload identity sign-in: missing " + ", ".join(missing)
    tok = Path(os.environ["ANTHROPIC_IDENTITY_TOKEN_FILE"])
    if not tok.is_file() or tok.stat().st_size == 0:
        return None, ("workload identity token file is missing or empty "
                      "(did the workflow's OIDC token step run first?)")
    return "workload identity", ""


# ---- OpenAlex with a daily stop -----------------------------------------------------------------
def utc_today() -> str:
    """OpenAlex's daily allowance resets at midnight UTC (rate-limit `resets_at`), so usage is keyed
    by the UTC date, not the laptop's."""
    return datetime.now(timezone.utc).date().isoformat()


def openalex_server_usage(h) -> float | None:
    """Today's usage of this key as OpenAlex counts it (GET /rate-limit: free, help.openalex.org),
    so spend from other machines or jobs sharing the key counts too. None when unavailable."""
    key = os.environ.get("OPENALEX_API_KEY")
    if h is None or not key:
        return None
    try:
        r = h.get("https://api.openalex.org/rate-limit", params={"api_key": key}, expect_json=True, cache=False)
        return float((r.get("rate_limit") or {}).get("daily_used_usd"))
    except Exception:                                    # noqa: BLE001
        return None



def metered_openalex(h, s5: dict, usage_path: Path | None = None):
    """OpenAlex client whose list-call usage (meta.cost_usd) is summed per day in
    data/s5/openalex_usage.json; it raises OpenAlexDailyStop once today's usage reaches
    `openalex.daily_stop_usd` (plan: $0.8, inside the free $1/day). Cached calls cost nothing,
    so re-running the next day resumes where it stopped."""
    from frontier_feed.ingest.openalex import OpenAlex

    path = usage_path or out("openalex_usage.json")
    server = openalex_server_usage(h)
    if server is not None:                               # the key's usage today, from any machine
        usage = store.load(path, {})
        today = utc_today()
        usage[today] = max(usage.get(today, 0.0), server)
        store.dump(path, usage)

    class Metered(OpenAlex):
        def _get(self, p, **kw):
            usage = store.load(path, {})
            today = utc_today()
            if usage.get(today, 0.0) >= s5["openalex"]["daily_stop_usd"]:
                raise OpenAlexDailyStop(f"OpenAlex usage today ${usage[today]:.2f} reached the daily stop "
                                        f"${s5['openalex']['daily_stop_usd']}; re-run tomorrow (cached calls are free)")
            before = self.cost_usd
            data = super()._get(p, **kw)
            if self.cost_usd != before:
                usage[today] = round(usage.get(today, 0.0) + self.cost_usd - before, 6)
                store.dump(path, usage)
            return data

    return Metered(h)
