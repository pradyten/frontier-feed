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

import json
import logging
import os
import sys
import time
from datetime import date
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


def estimate_requests(reqs: list[dict], kind: str, s5: dict, pipeline: dict) -> float:
    """Conservative cost estimate for requests not yet run: system + user characters /
    chars_per_token for input; `est_output_tokens[kind]` for output."""
    b = s5["budget"]
    total = 0.0
    for r in reqs:
        p = r["params"]
        chars = len(p.get("system") or "") + sum(len(m["content"]) for m in p["messages"])
        usage = {"input_tokens": chars / b["chars_per_token"], "output_tokens": b["est_output_tokens"][kind]}
        total += usage_cost(usage, p["model"], pipeline)
    return total


# ---- spend ledger -------------------------------------------------------------------------------
class Spend:
    """data/s5/spend.json: {"batches": {id: {"usd", "what", "collected"}}, "pending": {id: est}}."""

    def __init__(self, s5: dict, path: Path | None = None):
        self.s5 = s5
        self.path = path or out("spend.json")
        self.data = store.load(self.path, {"batches": {}, "pending": {}})

    @property
    def measured(self) -> float:
        return round(sum(b["usd"] for b in self.data["batches"].values()), 4)

    @property
    def pending(self) -> float:
        return round(sum(self.data["pending"].values()), 4)

    def check(self, estimate: float, what: str) -> None:
        """Raise BudgetExceeded if this batch could take spend past the hard stop."""
        b = self.s5["budget"]
        after = self.measured + self.pending + estimate
        if after > b["max_usd"]:
            raise BudgetExceeded(
                f"{what}: measured ${self.measured:.2f} + running ${self.pending:.2f} + this batch "
                f"~${estimate:.2f} = ${after:.2f} > hard stop ${b['max_usd']:.2f}. Stop and report (plan).")
        month = month_dev_spend()
        if month + self.pending + estimate > b["monthly_dev_cap_usd"]:
            raise BudgetExceeded(f"{what}: this month's development spend would pass "
                                 f"${b['monthly_dev_cap_usd']:.0f} (how-we-work §4). Ask the owner.")

    def submitted(self, batch_id: str, estimate: float) -> None:
        self.data["pending"][batch_id] = round(estimate, 4)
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
    from frontier_feed.night import anthropic_client as ac
    return ac()


def run_batches(name: str, reqs: list[dict], kind: str, s5: dict, pipeline: dict, *,
                dry_run: bool = False, client=None, poll_s: int = 60) -> dict[str, dict]:
    """Run `reqs` through the Batch API, resumably. Results go to data/s5/batches/<name>.jsonl as
    {"id", "text", "usage", "err"}; a re-run skips ids already collected and re-attaches to batches
    still running (state in <name>.state.json), so a stopped laptop run never pays twice.
    Missing or failed items are retried once. Returns {custom_id: parsed JSON} for successes.
    dry_run: print counts and the estimate, call nothing."""
    res_path = out("batches", f"{name}.jsonl")
    state_path = out("batches", f"{name}.state.json")
    done = {r["id"]: r for r in store.iter_jsonl(res_path)}
    state = store.load(state_path, {"running": [], "attempts": {}})
    todo = [r for r in reqs if r["custom_id"] not in done or done[r["custom_id"]].get("err")]
    est = estimate_requests(todo, kind, s5, pipeline)
    spend = Spend(s5)
    print(f"[{name}] {len(reqs)} requests, {len(reqs) - len(todo)} done, {len(todo)} to run; "
          f"estimated ${est:.2f} (estimated); spent so far ${spend.measured:.2f} (measured)", flush=True)
    if dry_run:
        return _parsed(done)
    client = client or anthropic_client()
    by_id = {r["custom_id"]: r for r in reqs}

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
        spend.collected(batch_id, usd, what)

    for b in list(state["running"]):                   # re-attach first
        collect(b, name)
        state["running"].remove(b)
        store.dump(state_path, state)

    for attempt in range(2):
        todo = [r for r in reqs if (r["custom_id"] not in done or done[r["custom_id"]].get("err"))
                and state["attempts"].get(r["custom_id"], 0) < 2]
        if not todo:
            break
        step = s5["budget"]["max_batch_requests"]
        for i in range(0, len(todo), step):
            chunk = todo[i:i + step]
            e = estimate_requests(chunk, kind, s5, pipeline)
            spend.check(e, name)
            bid = triage.submit(client, chunk)
            spend.submitted(bid, e)
            for r in chunk:
                state["attempts"][r["custom_id"]] = state["attempts"].get(r["custom_id"], 0) + 1
            state["running"].append(bid)
            store.dump(state_path, state)
            print(f"[{name}] batch ...{bid[-6:]}: {len(chunk)} requests, ~${e:.2f} (estimated)", flush=True)
            collect(bid, name)
            state["running"].remove(bid)
            store.dump(state_path, state)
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


# ---- OpenAlex with a daily stop -----------------------------------------------------------------
def metered_openalex(h, s5: dict, usage_path: Path | None = None):
    """OpenAlex client whose list-call usage (meta.cost_usd) is summed per day in
    data/s5/openalex_usage.json; it raises OpenAlexDailyStop once today's usage reaches
    `openalex.daily_stop_usd` (plan: $0.8, inside the free $1/day). Cached calls cost nothing,
    so re-running the next day resumes where it stopped."""
    from frontier_feed.ingest.openalex import OpenAlex

    path = usage_path or out("openalex_usage.json")

    class Metered(OpenAlex):
        def _get(self, p, **kw):
            usage = store.load(path, {})
            today = date.today().isoformat()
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
