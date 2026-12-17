#!/usr/bin/env python3
"""
#38: the claims-vs-evidence check and stated-limitations coverage, on eval/claims_set.yaml.

Question: does the check flag papers whose headline claims were publicly challenged as going beyond
their own evidence, without flagging normal papers? And does the limits slide end up carrying the
limitations the paper itself states?

Per paper, through the pipeline code (backend/frontier_feed/cards/):
    1. Inputs as V7: text (arXiv HTML -> LaTeX -> pypdf), key sections incl. results, concept
       background (eval/v7_eval.py prepare). Plus the paper's limitations section (extract).
    2. Card: v7 first attempt only (Sonnet, Batch API), span check and uncited rule (Haiku).
       No gate, rewrite or judge: the claims check doesn't depend on them.
    3. Claims check per model (default Haiku and Sonnet, Batch API, the night's exact request):
       claims.build_request -> assess (quotes located in code) -> apply -> span check of the added
       sentences (Haiku) -> decide.
Papers whose key sections have no results get "unclear" without a call, as in the night.

Metrics per model (counts only, no text):
    agreement      challenged papers flagged (overstated or clearly overstated) / challenged papers
    false alarms   normal papers flagged / normal papers
    unclear, drops, notes that survived, quotes located
    limitations    papers with stated limitations; of those, cards carrying at least one before
                   (the writer's card) and after (with the added sentences); limitation-level shares

Run from the eval/ folder: locally with ANTHROPIC_API_KEY set (same setup as cards_eval.py), or
keylessly through the private job repo's Dev runs workflow (workload identity, dev workspace).
A paper whose text can't be fetched is skipped and listed with its reason (`<status>@<host>`);
the report warns when fewer than --min-coverage (80%) of either set has usable text.
    python claims_eval.py                       # whole set, Haiku and Sonnet; stops past --max-usd
    python claims_eval.py --only cc01,cn01      # some papers
    python claims_eval.py --models claude-sonnet-5-5
    python claims_eval.py --report              # rebuild the report; no API calls
Expected cost (estimated): ~$0.05 a paper for both models, cards included; ~$1.5 for the 27 papers.

Output (eval/out/, gitignored): claims_eval.json (inputs, cards, answers, decisions, tokens) and
claims_report.md (counts only). Spend is logged to data/dev_spend.jsonl.
"""

import argparse
import copy
import json
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

import requests
import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))

import cards_eval as ce                     # noqa: E402  paper loading, pypdf text
import v7_eval as v7                        # noqa: E402  inputs, batches, token accounting
from frontier_feed import store             # noqa: E402
from frontier_feed.cards import checks, claims, concept_state, documents, extract, parse  # noqa: E402

CFG = v7.CFG
SET_FILE = HERE / "claims_set.yaml"
OUT_JSON = ce.OUT / "claims_eval.json"
OUT_REPORT = ce.OUT / "claims_report.md"
MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5"]
ISSUE = 38
FLAGGED = ("overstated", "clearly_overstated")
MIN_TEXT_CHARS = 2000          # less extracted text than this is not a paper (an error page, a stub)
# Default for --min-coverage: below this share of usable papers in either set, the report warns
# that the result is weak (skipped papers aren't random: blocked hosts are mostly journals).
MIN_COVERAGE = 0.80
# A proposed bar (opinion, for the owner to accept or change): the check is useful if it flags most
# challenged papers and rarely flags normal ones.
BAR = {"agreement": 0.70, "false_alarm": 0.15}


def load_set() -> list[dict]:
    s = yaml.safe_load(SET_FILE.read_text(encoding="utf-8"))
    return [{**p, "set": k} for k in ("challenged", "normal") for p in s[k]]


def cfg_for(model: str) -> dict:
    c = copy.deepcopy(CFG)
    c["claims"]["model"] = model
    return c


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def limitations_for(p: dict, extraction: str, key_text: str) -> str:
    """The paper's limitations section by the same path the key sections came from."""
    lim_max = CFG["claims"]["limitations_max_chars"]
    _, _, ref = p["source"].partition(":")
    raw = ce.TEXT_DIR / "s1" / ref.replace("/", "_")
    if extraction == "html":
        html = Path(str(raw) + ".html").read_bytes().decode("utf-8", "replace")
        secs = extract.x_html(html)["sections"]
        return extract.limitations_text(secs, key_text, lim_max)
    if extraction == "latex":
        secs = extract.x_latex(Path(str(raw) + ".eprint").read_bytes())["sections"]
        return extract.limitations_text(secs, key_text, lim_max)
    return extract.limitations_from_text(ce.load_paper(p)["text"], key_text, lim_max)


def has_results(paper_text: str) -> bool:
    # "[END OF MAIN TEXT ...]" (pypdf tail fallback) is a conclusion stand-in, not results
    return any(h in paper_text for h in ("\n[RESULTS]\n", "\n[MAIN TEXT"))


def message_text(msg: dict) -> str | None:
    if "error" in msg or msg.get("stop_reason") == "max_tokens":
        return None
    return "".join(b.get("text", "") for b in msg["content"] if b.get("type") == "text") or None


# ---------------------------------------------------------------------------
# Stages
# ---------------------------------------------------------------------------
def source_host(p: dict) -> str:
    kind, _, ref = p["source"].partition(":")
    return "arxiv.org" if kind == "arxiv" else (urlparse(ref).hostname or kind)


def fetch_failure(e: BaseException, p: dict) -> str:
    """'<status>@<host>' for a paper whose text couldn't be fetched (no URLs or text in it)."""
    resp = getattr(e, "response", None)
    if resp is not None and getattr(resp, "status_code", None):
        return f"{resp.status_code}@{urlparse(getattr(resp, 'url', '') or '').hostname or source_host(p)}"
    req = getattr(e, "request", None)
    host = urlparse(getattr(req, "url", "") or "").hostname if req is not None else None
    status = "not-a-pdf" if "did not return a PDF" in str(e) else type(e).__name__
    return f"{status}@{host or source_host(p)}"


FETCH_ERRORS = (requests.RequestException, RuntimeError, OSError, ValueError)


def usable(r: dict) -> bool:
    return "input" in r and not r.get("unavailable")


def stage_inputs(client, papers, R, state, save):
    """A paper whose text can't be fetched (HTTP or network error, not a PDF, too little text) is
    recorded as unavailable and skipped by every later stage; a re-run tries it again. The text is
    checked before any model call, so a skipped paper costs nothing."""
    print("Inputs (text, concepts, background, limitations) ...")
    for p in papers:
        r = R.setdefault(p["id"], {"usage": {}, "set": p["set"], "models": {}})
        if "input" in r:
            continue
        r.pop("unavailable", None)
        try:
            text = ce.load_paper(p)["text"]
            if len(text.strip()) < MIN_TEXT_CHARS:
                r["unavailable"] = f"empty@{source_host(p)}"
        except FETCH_ERRORS as e:
            r["unavailable"] = fetch_failure(e, p)
        if not r.get("unavailable"):
            try:            # HTML / LaTeX source fetches (their failures fall back to the PDF text)
                inp = v7.prepare(client, p, state, r["usage"])
            except FETCH_ERRORS as e:
                r["unavailable"] = fetch_failure(e, p)
        if r.get("unavailable"):
            save()
            print(f"  {p['id']}: unavailable ({r['unavailable']}), skipped", flush=True)
            continue
        paper_text = inp["docs"][0]["source"]["data"]
        inp["limits_text"] = limitations_for(p, inp["extraction"], paper_text)
        inp["has_results"] = has_results(paper_text)
        r["input"] = inp
        save()
        print(f"  {p['id']} {inp['extraction']} ({inp['how']}); results {inp['has_results']}; "
              f"limitations section {bool(inp['limits_text'])}", flush=True)


def stage_cards(client, papers, R, save):
    todo = [p for p in papers if usable(R[p["id"]]) and "card" not in R[p["id"]]]
    if not todo:
        return
    print(f"Cards (v7, first attempt): {len(todo)} ...")
    cc = CFG["cards"]
    reqs = [{"custom_id": f"{p['id']}-card", "params": documents.card_params(
        cc["model"], cc["max_tokens"], cc["effort"], R[p["id"]]["input"]["system"], R[p["id"]]["input"]["docs"])}
        for p in todo]
    out = v7.run_batch(client, reqs)
    for p in todo:
        r, msg = R[p["id"]], out.get(f"{p['id']}-card", {"error": "missing"})
        if "error" in msg:
            print(f"  {p['id']}: card call failed ({msg['error']})")
            continue
        v7.add(r["usage"], "card", cc["model"], msg["usage"]["input_tokens"], msg["usage"]["output_tokens"], batch=True)
        parsed, st = parse.parse(msg["content"]), Counter()
        ask = v7.make_ask(client, cc["checker_model"], r["usage"], "checks")
        checks.span_check(ask, parsed, r["input"]["kinds"], st)
        checks.uncited_rule(ask, parsed, r["input"]["kinds"], st)
        r["card"] = {"parsed": parsed, "stats": dict(st)}
        save()
        print(f"  {p['id']}: card checked ({len(claims.result_sentences(parsed))} result sentences)", flush=True)


# Estimated cost of one claims request on the Batch API, used only to refuse a batch that would
# pass --max-usd (estimated: ~7k input and ~3k output tokens incl. thinking; Haiku ~1/20 of Sonnet).
EST_REQUEST_USD = {"claude-haiku-5-5": 0.004, "claude-sonnet-5-5": 0.025}


def stage_claims(client, papers, R, models, save, budget_left):
    """budget_left(): dollars this run may still spend. Checked before each model's batch (with
    the batch's estimated cost) and before each paper's span check."""
    for model in models:
        cfg = cfg_for(model)
        todo = [p for p in papers if usable(R[p["id"]]) and "card" in R[p["id"]] and model not in R[p["id"]]["models"]]
        if not todo:
            continue
        calls = [p for p in todo if R[p["id"]]["input"]["has_results"]]
        est = len(calls) * EST_REQUEST_USD.get(model, 0.03)
        if est > budget_left():
            print(f"Stopping before the {model} batch: estimated ${est:.2f}, ${budget_left():.2f} left of --max-usd.")
            return
        print(f"Claims check, {model}: {len(todo)} (estimated ${est:.2f}) ...")
        reqs = [claims.build_request(f"{p['id']}-{model.split('-')[1]}", cfg, R[p["id"]]["input"]["docs"][0]["source"]["data"],
                                     R[p["id"]]["input"]["limits_text"], R[p["id"]]["card"]["parsed"]) for p in calls]
        out = v7.run_batch(client, reqs) if reqs else {}
        for p in todo:
            if budget_left() <= 0:
                print("Stopping: --max-usd reached inside the claims stage.")
                return
            r, inp = R[p["id"]], R[p["id"]]["input"]
            st = Counter()
            msg = out.get(f"{p['id']}-{model.split('-')[1]}")
            answer = None
            if msg is not None and "error" not in msg:
                v7.add(r["usage"], f"claims:{model}", model, msg["usage"]["input_tokens"],
                       msg["usage"]["output_tokens"], batch=True)
            text = message_text(msg) if msg is not None else None
            if text:
                try:
                    answer = claims.parse_answer(text)
                except (ValueError, KeyError, TypeError):
                    st["claims_unparsable"] += 1
            paper_text = inp["docs"][0]["source"]["data"]
            title = inp["docs"][0]["title"].removeprefix("PAPER: ")
            if not inp["has_results"]:
                result = claims.unclear("no results found")
            elif answer is None:
                result = claims.unclear("the check failed", failed=True)
                st["claims_failed"] += 1
            else:
                result = claims.assess(answer, paper_text, inp["limits_text"], len(inp["kinds"]), title, cfg, st)
            parsed = copy.deepcopy(r["card"]["parsed"])
            claims.apply(parsed, result, cfg, st)
            kinds, _ = claims.extend_docs(inp["kinds"], [None] * len(inp["kinds"]), result, None)
            claims.span_check_added(v7.make_ask(client, CFG["cards"]["checker_model"], r["usage"], "claims_span"),
                                    parsed, kinds, st)
            decision = claims.decide(parsed, result, cfg, st, at_publish=True)   # no retries in the eval
            r["models"][model] = {"answer": answer, "result": result, "decision": decision, "stats": dict(st),
                                  "added": [s for s in parsed["sentences"] if s["field"] == claims.FIELD]}
            save()
            print(f"  {p['id']}: {result['verdict']} (gap {result['max_gap']}) -> {decision['action']}; "
                  f"limitations {decision['limitations_stated']} stated, {decision['limitations_shown']} shown",
                  flush=True)


# ---------------------------------------------------------------------------
# Report (counts only)
# ---------------------------------------------------------------------------
def pct(a, b):
    return f"{a}/{b} = {a / b:.0%}" if b else "n/a"


def model_summary(rows: list[dict], model: str) -> tuple[list[str], dict]:
    done = [r for r in rows if model in r["models"]]
    ch = [r for r in done if r["set"] == "challenged"]
    no = [r for r in done if r["set"] == "normal"]
    v = lambda r: r["models"][model]["result"]["verdict"]          # noqa: E731
    d = lambda r: r["models"][model]["decision"]                    # noqa: E731
    flag_ch = sum(v(r) in FLAGGED for r in ch)
    flag_no = sum(v(r) in FLAGGED for r in no)
    st = Counter()
    for r in done:
        st.update(r["models"][model]["stats"])
    with_lims = [r for r in done if d(r)["limitations_stated"]]
    before = sum(d(r)["limitations_on_card"] > 0 for r in with_lims)
    after = sum(d(r)["limitations_shown"] > 0 for r in with_lims)
    stated = sum(d(r)["limitations_stated"] for r in done)
    k = CFG["claims"]["max_limitations"]
    top = sum(min(d(r)["limitations_stated"], k) for r in with_lims)
    top_shown = sum(min(d(r)["limitations_shown"], min(d(r)["limitations_stated"], k)) for r in with_lims)
    usd = sum(v7.cost({m: u for m, u in r["usage"].get(f"claims:{model}", {}).items()}) for r in done)
    calls = sum(1 for r in done if r["usage"].get(f"claims:{model}"))
    m = {"agreement": flag_ch / len(ch) if ch else None, "false_alarm": flag_no / len(no) if no else None}
    lines = [
        f"### {model}",
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| **Agreement**: challenged papers flagged | {pct(flag_ch, len(ch))} |",
        f"| of which clearly overstated (dropped) | {sum(v(r) == 'clearly_overstated' for r in ch)} |",
        f"| **False alarms**: normal papers flagged | {pct(flag_no, len(no))} |",
        f"| of which dropped | {sum(v(r) == 'clearly_overstated' for r in no)} |",
        f"| Unclear (challenged / normal) | {sum(v(r) == 'unclear' for r in ch)} / {sum(v(r) == 'unclear' for r in no)} |",
        f"| Actions keep / downgrade / drop / held | {sum(d(r)['action'] == 'keep' for r in done)} / "
        f"{sum(d(r)['action'] == 'downgrade' for r in done)} / {sum(d(r)['action'] == 'drop' for r in done)} / "
        f"{sum(d(r)['action'] == 'held' for r in done)} |",
        f"| Downgraded with an unverified claim (no note) | {sum(bool(d(r).get('unverified_claim')) for r in done)} |",
        f"| Drops avoided for lack of located evidence | {st['claims_drop_without_evidence']} |",
        f"| Overstated notes usable / unusable | {st['claims_note_ok']} / {st['claims_note_unusable']} |",
        f"| Quotes located | {pct(st['claims_quote_found'], st['claims_quote_found'] + st['claims_quote_missing'])} |",
        f"| Added sentences passing the span check | {pct(st['claims_span_supported'] + st['claims_span_partial'], st['claims_sentences_added'])} |",
        f"| **Limitations coverage**: papers with stated limitations whose card carries one, before → after | "
        f"{pct(before, len(with_lims))} → {pct(after, len(with_lims))} |",
        f"| Stated limitations on the card, before → after (all {stated}) | "
        f"{pct(sum(d(r)['limitations_on_card'] for r in done), stated)} → {pct(sum(d(r)['limitations_shown'] for r in done), stated)} |",
        f"| Top {k} stated limitations shown after | {pct(top_shown, top)} |",
        f"| Limitations left out for lack of room in the limits block | {st['claims_limitation_no_room']} |",
        f"| Cost of the check (Batch API) | ${usd:.3f} for {calls} papers"
        + (f", ${usd / calls:.4f} a paper |" if calls else " |"),
        "",
    ]
    return lines, m


def coverage_lines(papers, R, min_coverage: float) -> list[str]:
    """Usable papers per set, the skipped ones with their reasons, and a warning below the bar."""
    out = ["## Papers with usable text", "", "| Set | Usable | Skipped (reason) |", "|---|---|---|"]
    warn = []
    for name in ("challenged", "normal"):
        ps = [p for p in papers if p["set"] == name]
        if not ps:
            continue
        ok = [p for p in ps if usable(R.get(p["id"], {}))]
        skipped = [f"{p['id']} unavailable ({R[p['id']]['unavailable']})" for p in ps
                   if R.get(p["id"], {}).get("unavailable")]
        out.append(f"| {name} | {pct(len(ok), len(ps))} | {'; '.join(skipped) or '-'} |")
        if len(ok) / len(ps) < min_coverage:
            warn.append(f"**Warning: only {len(ok)} of {len(ps)} {name} papers have usable text "
                        f"(below {min_coverage:.0%}); the {name} numbers below are weak.**")
    return out + [""] + warn + ([""] if warn else [])


def report(papers, R, models, min_coverage: float = MIN_COVERAGE) -> str:
    rows = [R[p["id"]] | {"id": p["id"]} for p in papers if p["id"] in R and usable(R[p["id"]]) and "card" in R[p["id"]]]
    cover = coverage_lines(papers, R, min_coverage)
    if not rows:
        return "# #38 claims-vs-evidence eval\n\n" + "\n".join(cover) + "\nNo results yet.\n"
    n_ch = sum(r["set"] == "challenged" for r in rows)
    out = ["# #38 claims-vs-evidence eval", "", *cover,
           f"Set: `eval/claims_set.yaml`, {n_ch} challenged + {len(rows) - n_ch} normal papers with a checked card. "
           f"Thresholds: overstated at gap ≥ {CFG['claims']['overstated_at']}, dropped at ≥ {CFG['claims']['drop_at']}. "
           "All numbers measured. Biases: famous papers (reception may leak into the model), AI-heavy, binary labels.",
           f"Proposed bar (opinion): agreement ≥ {BAR['agreement']:.0%} and false alarms ≤ {BAR['false_alarm']:.0%}.", ""]
    for model in models:
        lines, m = model_summary(rows, model)
        out += lines
        if m["agreement"] is not None and m["false_alarm"] is not None:
            ok = m["agreement"] >= BAR["agreement"] and m["false_alarm"] <= BAR["false_alarm"]
            out += [f"Against the proposed bar: **{'meets it' if ok else 'misses it'}**.", ""]
    out += ["## Per paper (verdict, worst gap, action, limitations stated/on card/shown)", "",
            "| Paper | Set | Extraction | " + " | ".join(m.split("-")[1] for m in models) + " |",
            "|---|---|---|" + "---|" * len(models)]
    for r in rows:
        cells = []
        for m in models:
            x = r["models"].get(m)
            if not x:
                cells.append("-")
                continue
            res, dec = x["result"], x["decision"]
            cells.append(f"{res['verdict']} ({res['max_gap']}) {dec['action']}; "
                         f"{dec['limitations_stated']}/{dec['limitations_on_card']}/{dec['limitations_shown']}")
        out.append(f"| {r['id']} | {r['set']} | {r['input']['extraction']} | " + " | ".join(cells) + " |")
    spent = sum(v7.cost(u) for r in rows for u in r["usage"].values())
    out += ["", f"Total eval spend recorded in the output file: ${spent:.2f} (list price for sync calls, half for batches)."]
    return "\n".join(out) + "\n"


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", help="paper ids, comma-separated")
    ap.add_argument("--models", default=",".join(MODELS))
    ap.add_argument("--report", action="store_true", help="rebuild the report; no API calls")
    ap.add_argument("--max-usd", type=float, default=5.0, help="stop before the next stage past this spend")
    ap.add_argument("--min-coverage", type=float, default=MIN_COVERAGE,
                    help="warn when fewer than this share of a set's papers have usable text")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    models = [m.strip() for m in args.models.split(",") if m.strip()]
    papers = load_set()
    if args.only:
        keep = {x.strip() for x in args.only.split(",")}
        papers = [p for p in papers if p["id"] in keep]
    ce.OUT.mkdir(parents=True, exist_ok=True)
    R = json.loads(OUT_JSON.read_text(encoding="utf-8")) if OUT_JSON.exists() else {}
    save = lambda: OUT_JSON.write_text(json.dumps(R, indent=1), encoding="utf-8")   # noqa: E731
    spent = lambda: sum(v7.cost(u) for r in R.values() for u in r.get("usage", {}).values())  # noqa: E731

    if not args.report:
        client = ce.anthropic.Anthropic()
        before = spent()
        left = lambda: args.max_usd - (spent() - before)   # noqa: E731
        stages = [lambda: stage_inputs(client, papers, R, concept_state.load(), save),
                  lambda: stage_cards(client, papers, R, save),
                  lambda: stage_claims(client, papers, R, models, save, left)]
        for run in stages:
            if spent() - before > args.max_usd:
                print(f"Stopping: spend this run passed ${args.max_usd:.2f}.")
                break
            run()
        this_run = spent() - before
        if this_run > 0:
            total = store.append_spend(v7.SPEND_LOG, ISSUE, this_run, "claims eval")
            print(f"Spent ${this_run:.2f} this run; dev spend log total ${total:.2f}")

    OUT_REPORT.write_text(report(papers, R, models, args.min_coverage), encoding="utf-8")
    print(f"Wrote {OUT_REPORT}")


if __name__ == "__main__":
    main()
