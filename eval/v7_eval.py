#!/usr/bin/env python3
"""
V7 (#24): the assembled v7 card approach on a paper set, through the pipeline code in
backend/frontier_feed/cards/ (extraction, documents, parsing, checks, gate).

Per paper:
    1. Text: arXiv HTML -> LaTeX source -> pypdf (S1); key sections incl. results.
    2. Context: expert commentary when it exists; Haiku picks the concepts the result needs and
       fetches their background (T1); concept statuses from config/concept_state.local.yaml.
    3. Card: Sonnet 5.5, effort medium, Citations documents, labelled lines (Batch API).
    4. Checks: span check, uncited-sentence rule (attach or delete), quality gate.
    5. One rewrite with the reasons, then drop.
    6. Opus judge on every card version (evaluation only).
With --gate-compare the gate runs with Haiku and with Sonnet on every card version, and each check
is compared with the judge's matching criterion (hook <-> hook_readable, terms <-> jargon). The
pipeline decision uses --gate-model.
With --baseline (held-out) a T1-style card (eval/concept_test.py: v5 + concept background, no
citations) is made for every paper, judged alone and against the v7 card in both orders.

Run (same setup as cards_eval.py)
    python v7_eval.py --set dev --gate-compare
    python v7_eval.py --set held_out --gate-model claude-haiku-5-5 --baseline
    python v7_eval.py --set dev --report        # rebuild the report; no API calls

Output (eval/out/, gitignored): v7_<set>.json (inputs, every attempt, checks, verdicts, tokens)
and v7_<set>_report.md (counts only). Spend is logged to data/dev_spend.jsonl.
"""

import argparse
import copy
import json
import sys
import time
from collections import Counter
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "backend"))

import cards_eval as ce                     # noqa: E402  paper loading (metadata, pypdf), limits
import citations_test as t2                 # noqa: E402  commentary for a paper
import concept_test as ct                   # noqa: E402  T1 baseline card
import judge                                # noqa: E402  Opus judge
from frontier_feed import store             # noqa: E402
from frontier_feed.cards import checks, concept_state, context, documents, evidence, extract, parse  # noqa: E402
from frontier_feed.config import DATA, PROMPTS  # noqa: E402

CFG = yaml.safe_load((HERE.parent / "config" / "pipeline.yaml").read_text(encoding="utf-8"))
CC = CFG["cards"]
LIST = {m: (CFG["prices"][f"{m}-list"]["input"], CFG["prices"][f"{m}-list"]["output"])
        for m in ("claude-sonnet-5-5", "claude-haiku-5-5", "claude-opus-5-5")}
HAIKU, SONNET, OPUS = "claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"
GATE_MODELS = [HAIKU, SONNET]
SPEND_LOG = DATA / "dev_spend.jsonl"
ISSUE = 24


# ---------------------------------------------------------------------------
# Model calls with token accounting
# ---------------------------------------------------------------------------
def add(usage: dict, key: str, model: str, u_in: int, u_out: int, batch: bool = False) -> None:
    m = usage.setdefault(key, {}).setdefault(model + ("|batch" if batch else ""), {"in": 0, "out": 0})
    m["in"] += u_in
    m["out"] += u_out


def cost(usage_part: dict) -> float:
    total = 0.0
    for m, u in usage_part.items():
        model, _, batch = m.partition("|")
        p_in, p_out = LIST[model]
        total += (u["in"] * p_in + u["out"] * p_out) / 1e6 * (0.5 if batch else 1.0)
    return total


def make_ask(client, model: str, usage: dict, key: str, effort: str = "medium"):
    def ask(system: str, body: str, schema: dict) -> dict:
        for attempt in range(3):
            try:
                msg = client.messages.create(
                    model=model, max_tokens=16000 if model != HAIKU else 8000, system=system,
                    messages=[{"role": "user", "content": body}],
                    # this SDK version has no output_config argument yet, so send it as a raw body field
                    extra_body={"output_config": {"effort": effort,
                                                  "format": {"type": "json_schema", "schema": schema}}})
                break
            except ce.anthropic.APIStatusError as e:
                if attempt == 2 or e.status_code not in (429, 500, 529):
                    raise
                time.sleep(20 * (attempt + 1))
        add(usage, key, model, msg.usage.input_tokens, msg.usage.output_tokens)
        if msg.stop_reason != "end_turn":
            raise RuntimeError(f"{model} stopped on {msg.stop_reason}")
        return json.loads("".join(b.text for b in msg.content if b.type == "text"))
    return ask


def run_batch(client, requests_: list) -> dict:
    batch = client.messages.batches.create(requests=requests_)
    print(f"  batch {batch.id[-8:]}: {len(requests_)} requests", flush=True)
    while client.messages.batches.retrieve(batch.id).processing_status != "ended":
        time.sleep(30)
    out = {}
    for r in client.messages.batches.results(batch.id):
        out[r.custom_id] = (r.result.message.model_dump() if r.result.type == "succeeded"
                            else {"error": r.result.type})
    return out


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def paper_text(p: dict, data: dict) -> tuple[str, str, str]:
    """(key sections, extraction path, how) by the S1 order: HTML, LaTeX source, pypdf."""
    kind, _, ref = p["source"].partition(":")
    if kind == "arxiv":
        raw_dir = ce.TEXT_DIR / "s1"
        raw_dir.mkdir(parents=True, exist_ok=True)
        html_path = raw_dir / (ref.replace("/", "_") + ".html")
        if not html_path.exists():
            r = ce.requests.get(f"https://arxiv.org/html/{ref}", headers=ce.UA, timeout=120)
            html_path.write_bytes(r.content if r.ok else b"")
            time.sleep(3)
        html = html_path.read_bytes()
        if b"ltx_document" in html:
            text, how, ok = extract.key_sections(extract.x_html(html.decode("utf-8", "replace"))["sections"])
            if ok:
                return text, "html", how
        src_path = raw_dir / (ref.replace("/", "_") + ".eprint")
        if not src_path.exists():
            r = ce.requests.get(f"https://arxiv.org/e-print/{ref}", headers=ce.UA, timeout=120)
            src_path.write_bytes(r.content if r.ok else b"")
            time.sleep(3)
        blob = src_path.read_bytes()
        if blob:
            text, how, ok = extract.key_sections(extract.x_latex(blob)["sections"])
            if ok:
                return text, "latex", how
    text, how = ce.key_sections(data["text"])
    return text, "pypdf", how


def prepare(client, p: dict, state: dict, usage: dict) -> dict:
    data = ce.load_paper(p)
    m = data["meta"]
    key_text, path, how = paper_text(p, data)
    commentary, outlet = t2.commentary_for(p)
    ask = make_ask(client, CC["checker_model"], usage, "context")
    concepts = context.pick_concepts(ask, ce.load_reader_profile(), m["title"], m["abstract"],
                                     key_text.split("\n\n[", 1)[0], CC["max_concepts"])
    bg = context.background_for(ask, m["title"], concepts, ce.OUT / "concepts")
    names = [c["concept"] for c in bg]
    docs, kinds = documents.build(m, key_text, (outlet, commentary) if commentary else None, bg)
    system = documents.system_prompt(
        (PROMPTS / CC["prompt"]).read_text(encoding="utf-8"), ce.load_reader_profile(),
        concept_state.field_summary(p["field"], state), concept_state.status_block(names, state))
    return {"docs": docs, "kinds": kinds, "system": system, "extraction": path, "how": how,
            "concepts": names, "statuses": concept_state.statuses(names, state),
            "background_found": sum(bool(b["source"]) for b in bg),
            "tags": {"field": p["field"], "year": (m["published"] or "")[:4],
                     "evidence": evidence.evidence_level(m)}}


# ---------------------------------------------------------------------------
# Checks on one card version
# ---------------------------------------------------------------------------
def run_gates(client, pid: str, inp: dict, a: dict, usage: dict, gate_models: list, gate_model: str) -> None:
    """The #43 gate on one card version: trim slides beyond the cap tolerance, then (a) the hook by
    the hook model on the hook only, (b) understood by the gate model; body terms are hints.
    The version's own trim + gate cost is kept in a["gate_cost"] for the pipeline cost."""
    if "parsed_pre_trim" in a:                 # re-scoring: start again from the untrimmed card
        a["parsed"] = copy.deepcopy(a["parsed_pre_trim"])
    else:
        a["parsed_pre_trim"] = copy.deepcopy(a["parsed"])
    statuses = "\n".join(f"- {c}: {s}" for c, s in inp["statuses"].items()) or "(none)"
    own, st = {}, Counter()
    over = checks.trim_slides(make_ask(client, CC["checker_model"], own, "trim"), a["parsed"], CC["word_caps"],
                              CC["cap_tolerance"], inp["kinds"], st)
    shown_before = a.get("shown")
    a["card"] = parse.as_card(a["parsed"], inp["tags"])
    a["shown"] = parse.shown(a["card"])
    a["limits"] = ce.limit_issues({**a["card"], "concepts_outside_profile": [c for c, _ in a["parsed"]["explains"]]})
    if shown_before and a["shown"] != shown_before:
        a["judge_stale"] = True               # the trim changed what the reader sees
    hook_ask, hook_seen = make_ask(client, CC["hook_model"], own, "hook", effort=CC["hook_effort"]), {}

    def hook(system, body, schema):           # one hook call per version, even with several gate models
        if body not in hook_seen:
            hook_seen[body] = hook_ask(system, body, schema)
        return hook_seen[body]
    a["gates"] = {}
    for gm in gate_models:
        a["gates"][gm] = checks.gate(make_ask(client, gm, own, f"gate:{gm}"), hook, a["card"], a["shown"],
                                     ce.load_reader_profile(), statuses,
                                     st if gm == gate_model else Counter(), paper=judge.paper_context(pid))
    a["stats"] = {k: v for k, v in a["stats"].items() if not k.startswith(("gate_", "trim"))} | dict(st)
    a["outcome"] = checks.outcome(a["parsed"], a["gates"][gate_model], over)
    a["gate_cost"] = {k: cost(u) for k, u in own.items()}
    for k, u in own.items():
        for m, t in u.items():
            add(usage, k, m.split("|")[0], t["in"], t["out"])
    a["gate_version"] = 3


def check_attempt(client, pid: str, inp: dict, msg: dict, usage: dict, gate_models: list, gate_model: str) -> dict:
    stats = Counter()
    parsed = parse.parse(msg["content"])
    first_missing = list(parsed["missing"])
    ask = make_ask(client, CC["checker_model"], usage, "checks")
    checks.span_check(ask, parsed, inp["kinds"], stats)
    checks.uncited_rule(ask, parsed, inp["kinds"], stats)
    card = parse.as_card(parsed, inp["tags"])
    limits = ce.limit_issues({**card, "concepts_outside_profile": [c for c, _ in parsed["explains"]]})
    a = {"text": parsed["text"], "parsed_ok": not first_missing, "parsed": parsed, "card": card,
         "shown": parse.shown(card), "stats": dict(stats), "limits": limits, "rewrite_version": 2,
         "tokens": {"in": msg["usage"]["input_tokens"], "out": msg["usage"]["output_tokens"],
                    "stop": msg["stop_reason"]}}
    run_gates(client, pid, inp, a, usage, gate_models, gate_model)
    return a


def judge_card(client, pid: str, shown: str, usage: dict) -> dict:
    body = f"{judge.paper_context(pid)}\n\nCARD\n{shown}"
    verdicts, u = judge.ask(client, judge.SINGLE_TASK, body, judge.SINGLE_SCHEMA)
    add(usage, "judge", OPUS, u["in"], u["out"])
    return {k: v["verdict"] for k, v in verdicts.items()} | {"reasons": {k: v["reason"] for k, v in verdicts.items()}}


def judge_pair(client, pid: str, a: str, b: str, usage: dict) -> dict:
    """Both orders; a verdict counts only if the orders agree. a = v7, b = T1 baseline."""
    res = []
    for first, second, names in ((a, b, {"1": "v7", "2": "t1"}), (b, a, {"1": "t1", "2": "v7"})):
        body = f"{judge.paper_context(pid)}\n\nCARD 1\n{first}\n\nCARD 2\n{second}"
        v, u = judge.ask(client, judge.PAIR_TASK, body, judge.PAIR_SCHEMA)
        add(usage, "judge", OPUS, u["in"], u["out"])
        res.append({k: names.get(x["verdict"], "tie") for k, x in v.items()})
    return {k: res[0][k] if res[0][k] == res[1][k] else "inconsistent" for k in judge.PAIR_KEYS}


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", default="dev", choices=["dev", "held_out"])
    ap.add_argument("--only", help="paper ids, comma-separated")
    ap.add_argument("--gate-model", default=CC["gate_model"], choices=GATE_MODELS)
    ap.add_argument("--gate-compare", action="store_true", help="run the gate with Haiku and Sonnet")
    ap.add_argument("--baseline", action="store_true", help="T1-style baseline cards and pairwise judge")
    ap.add_argument("--report", action="store_true", help="rebuild the report; no API calls")
    ap.add_argument("--regate", action="store_true",
                    help="re-gate every saved card version with Haiku and Sonnet on the #40 checks; no new cards")
    args = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")
    papers = yaml.safe_load(ce.SETS_FILE.read_text(encoding="utf-8"))[args.set]
    if args.only:
        keep = {x.strip() for x in args.only.split(",")}
        papers = [p for p in papers if p["id"] in keep]
    path = ce.OUT / f"v7_{args.set}.json"
    R = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    save = lambda: path.write_text(json.dumps(R, indent=1), encoding="utf-8")   # noqa: E731

    if not args.report:
        client = ce.anthropic.Anthropic()
        state = concept_state.load()
        gate_models = GATE_MODELS if args.gate_compare else [args.gate_model]
        spent_before = sum(cost(u) for r in R.values() for u in r.get("usage", {}).values())

        print("Inputs (text, commentary, concepts, background) ...")
        for p in papers:
            r = R.setdefault(p["id"], {"usage": {}, "attempts": []})
            if "input" not in r:
                r["input"] = prepare(client, p, state, r["usage"])
                save()
                i = r["input"]
                print(f"  {p['id']} {i['extraction']} ({i['how']}); docs {','.join(i['kinds'])}; "
                      f"concepts {len(i['concepts'])}, background {i['background_found']}", flush=True)

        # #43: re-score saved pipeline versions under the current gate (trim, Opus hook, Haiku
        # understood). Versions scored under an older gate keep that result as outcome_v<n>.
        for p in papers:
            r = R[p["id"]]
            # rewrites made with the #24 first instruction are archived unscored (#40)
            while len(r["attempts"]) > 1 and r["attempts"][1].get("rewrite_version") != 2:
                r.setdefault("old_rewrites", []).append(r["attempts"].pop(1))
            for a in r["attempts"]:
                if a.get("gate_version") != 3:
                    v = a.get("gate_version", 1)
                    a[f"gates_v{v}"], a[f"outcome_v{v}"] = a.pop("gates", {}), a.pop("outcome", {})
                    run_gates(client, p["id"], r["input"], a, r["usage"], gate_models, args.gate_model)
                    save()
                    print(f"  {p['id']} scored: pass {a['outcome']['passed']}", flush=True)
            # a first attempt that now passes needs no rewrite: a saved one goes unused (not counted)
            while len(r["attempts"]) > 1 and r["attempts"][0]["outcome"]["passed"]:
                r.setdefault("unused_rewrites", []).append(r["attempts"].pop(1))
            save()
        papers_done = args.regate        # --regate: re-score saved versions only, no new cards

        for n in range(1 + CC["max_rewrites"]) if not papers_done else []:
            todo = [p for p in papers if len(R[p["id"]]["attempts"]) == n and
                    (n == 0 or not R[p["id"]]["attempts"][-1]["outcome"]["passed"])]
            if not todo:
                continue
            print(f"Cards, attempt {n + 1}: {len(todo)} ...")
            reqs = []
            for p in todo:
                r = R[p["id"]]
                last = r["attempts"][-1] if n else None
                extra = (checks.rewrite_turns(last["text"], last["outcome"]["reasons"], last["outcome"]["hints"],
                                              CC["word_caps"]) if last else None)
                reqs.append({"custom_id": f"{p['id']}-a{n + 1}", "params": documents.card_params(
                    CC["model"], CC["max_tokens"], CC["effort"], r["input"]["system"], r["input"]["docs"], extra)})
            out = run_batch(client, reqs)
            for p in todo:
                r, msg = R[p["id"]], out.get(f"{p['id']}-a{n + 1}", {"error": "missing"})
                if "error" in msg:
                    print(f"  {p['id']}: card call failed ({msg['error']})")
                    continue
                add(r["usage"], "card", CC["model"], msg["usage"]["input_tokens"], msg["usage"]["output_tokens"], batch=True)
                a = check_attempt(client, p["id"], r["input"], msg, r["usage"], gate_models, args.gate_model)
                r["attempts"].append(a)
                save()
                o = a["outcome"]
                print(f"  {p['id']}: {'pass' if o['passed'] else 'fail'} (faithful {o['faithful']}, "
                      f"gate {o['gate_passed']}, {len(o['reasons'])} reasons)", flush=True)

        print("Opus judge ...")
        for p in papers:
            for a in R[p["id"]]["attempts"]:
                if "judge" not in a or a.get("judge_stale"):
                    if a.get("judge_stale"):
                        a["judge_pre_trim"] = a.get("judge")
                    a["judge"] = judge_card(client, p["id"], a["shown"], R[p["id"]]["usage"])
                    a.pop("judge_stale", None)
                    save()

        if args.baseline:
            print("T1 baseline cards and pairwise judge ...")
            ce.PROMPT_FILE = ct.PROMPT
            system = ce.system_prompt().replace(
                '  "doors":', '  "explanations": [{"concept": "...", "sentence": "..."}],\n  "doors":') \
                + ct.EXPLANATIONS_FORMAT
            for p in papers:
                r = R[p["id"]]
                if "baseline" not in r:
                    b = ct.run_paper(client, system, p, ce.load_paper(p))
                    for m, u in b["usage"].items():
                        add(r["usage"], "baseline", m, u["in"], u["out"])
                    r["baseline"] = {"raw": b["raw"]}
                    save()
                bl = r["baseline"]
                if "judge" not in bl:
                    bl["judge"] = judge_card(client, p["id"], judge.card_for_judge(bl["raw"]), r["usage"])
                    save()
                final = r["attempts"][-1] if r["attempts"] else None
                if final and "pair" not in r:      # every paper, kept or dropped: same papers as T1
                    r["pair"] = judge_pair(client, p["id"], final["shown"], judge.card_for_judge(bl["raw"]), r["usage"])
                    save()

        spent = sum(cost(u) for r in R.values() for u in r.get("usage", {}).values()) - spent_before
        if spent > 0:
            total = store.append_spend(SPEND_LOG, ISSUE, spent, f"v7 eval {args.set}")
            print(f"Spent ${spent:.2f} this run; dev spend log total ${total:.2f}")

    rep = report(papers, R, args)
    out = ce.OUT / f"v7_{args.set}_report.md"
    out.write_text(rep, encoding="utf-8")
    print(f"Wrote {out}")


# ---------------------------------------------------------------------------
# Report (counts only)
# ---------------------------------------------------------------------------
def pct(a, b):
    return f"{a}/{b} = {a / b:.0%}" if b else "n/a"


CAP_MONTH = 25.0                 # requirements §10, hard cap
TRIAGE_MONTH = (5.0, 7.0)        # estimated after #34 (DECISIONS 2026-12-05, S4 outcomes)


def median(xs):
    xs = sorted(xs)
    return (xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2) if xs else 0


def fail_kind(reason: str) -> str:
    if reason.startswith("Missing"):
        return "missing fields"
    if "not_supported" in reason or "not_checked" in reason:
        return "not supported by its passages"
    if "in the hook" in reason or reason.startswith("[hook]"):
        return "hook not readable (incl. undefined term in headline/line)"
    if reason.startswith("[card]"):
        return "not understood"
    if "over the word cap" in reason:
        return "over a word cap"
    return "other"


def report(papers, R, args) -> str:
    rows = [r for p in papers if (r := R.get(p["id"])) and r.get("attempts")]
    n = len(rows)
    if not n:
        return f"# V7 eval: {args.set}\n\nNo cards yet.\n"
    gm = args.gate_model
    firsts = [r["attempts"][0] for r in rows]
    finals = [r["attempts"][-1] for r in rows]
    versions = [a for r in rows for a in r["attempts"]]
    every = versions + [a for r in rows for a in r.get("old_rewrites", [])]
    st = Counter()
    for a in versions:
        st.update({k: v for k, v in a["stats"].items() if not k.startswith("gate_")})
        g = a["gates"].get(gm)
        if g:
            st["gate_hook_fail"] += not g["hook_readable"]
            st["gate_understood_fail"] += not g["understood"]
            st["gate_overflow"] += bool(a["outcome"]["overflows"])
    kept = sum(f["outcome"]["passed"] for f in finals)
    rewritten = [r for r in rows if len(r["attempts"]) > 1]
    sents = [s for a in firsts for s in a["parsed"]["sentences"]]
    L = [f"# V7 eval: {args.set} (gate model {gm})", "", "## Pipeline", "",
         f"- Papers: {n}. Extraction: " + ", ".join(f"{k} {v}" for k, v in
                                                     Counter(r["input"]["extraction"] for r in rows).items()),
         f"- Documents: commentary {sum('commentary' in r['input']['kinds'] for r in rows)}; concepts picked "
         f"{sum(len(r['input']['concepts']) for r in rows)}, background found {sum(r['input']['background_found'] for r in rows)}",
         f"- Parse (first attempt, all fields): {pct(sum(a['parsed_ok'] for a in firsts), n)}",
         f"- Sentences cited by the writer (first attempt): "
         f"{pct(sum(bool(s['citations']) and not s.get('inherited') for s in sents), len(sents))}",
         f"- Span check (pipeline versions): supported {st['span_supported']}, partial {st['span_partial']}, "
         f"not supported {st['span_not_supported']}, not checked {st['span_not_checked']}; items re-asked "
         f"{st['span_retried_items']}, still missing {st['span_missing_after_retry']}",
         f"- Uncited-sentence rule: uncited {st['uncited']}, took the slide's citations {st['uncited_attached']}, "
         f"deleted {st['uncited_deleted']} (fields emptied {st['field_emptied_by_rule']}); re-asked {st['uncited_retried_items']}",
         f"- Gate ({gm}; pipeline versions): hook failed {st['gate_hook_fail']}, not understood "
         f"{st['gate_understood_fail']}, over a word cap {st['gate_overflow']}",
         f"- First attempt: faithful {pct(sum(a['outcome']['faithful'] for a in firsts), n)}, gate "
         f"{pct(sum(a['outcome']['gate_passed'] for a in firsts), n)}, **pass {pct(sum(a['outcome']['passed'] for a in firsts), n)}**",
         f"- Rewrites {len(rewritten)}; passed after rewrite "
         f"{sum(r['attempts'][-1]['outcome']['passed'] for r in rewritten)}; **kept {pct(kept, n)}, dropped {n - kept}**",
         "", "### Undefined body terms per card (gate hints, logged metric)", ""]
    if rewritten:
        before = [r["attempts"][0]["gates"][gm]["body_terms"] for r in rewritten]
        after = [r["attempts"][-1]["gates"][gm]["body_terms"] for r in rewritten]
        L.append(f"- Rewritten cards ({len(rewritten)}): median {median(before)} before → {median(after)} after "
                 f"(range {min(before)}–{max(before)} → {min(after)}–{max(after)})")
    L.append(f"- All first attempts: median {median([a['gates'][gm]['body_terms'] for a in firsts])}")
    ex = lambda a: len(a["card"]["explains"])   # noqa: E731
    L.append(f"- Concepts explained (EXPLAINS): first attempts median {median([ex(a) for a in firsts])}, "
             f"final versions median {median([ex(a) for a in finals])}, max {max(ex(a) for a in finals)}")
    L += ["", "### Why cards failed (by kind)", "", "| Kind | First attempt | Rewrite |", "|---|---|---|"]
    k1 = Counter(fail_kind(x) for a in firsts for x in a["outcome"]["reasons"])
    k2 = Counter(fail_kind(x) for r in rewritten for x in r["attempts"][-1]["outcome"]["reasons"])
    L += [f"| {k} | {k1[k]} | {k2[k]} |" for k in sorted(set(k1) | set(k2))] or ["| none | | |"]

    # gate checks vs the Opus judge, on the pipeline versions scored under the current gate
    scored = [a for a in versions if a.get("gate_version") == 3 and "judge" in a and gm in a["gates"]]
    if scored:
        hook = sum(a["gates"][gm]["hook_readable"] == (a["judge"]["hook_readable"] == "yes") for a in scored)
        und = sum(a["gates"][gm]["understood"] == (a["judge"]["understood"] == "yes") for a in scored)
        L += ["", "## Gate checks vs Opus judge (pipeline versions)", "",
              f"- (a) hook, {CC['hook_model']} at effort {CC['hook_effort']} on the hook only: agrees {pct(hook, len(scored))}",
              f"- (b) understood, {gm}: agrees {pct(und, len(scored))}"]
    trims = Counter()
    for a in versions:
        trims.update({k: v for k, v in a["stats"].items() if k.startswith("trim")})
    L += [f"- Trim: slides trimmed {trims['trim_slides']}, sentences shortened {trims['trim_sentences_changed']}, "
          f"dropped {trims['trim_sentences_dropped']}, reverted after the span check {trims['trim_reverted']}, "
          f"slides still over the tolerance {trims['trim_still_over']}"]

    # cost and cards per day (pipeline versions only: unused and archived rewrites aren't counted)
    n_versions = len(versions)
    all_checked = n_versions + sum(len(r.get("old_rewrites", [])) + len(r.get("unused_rewrites", [])) for r in rows)
    card_cost = sum((a["tokens"]["in"] * LIST[CC["model"]][0] + a["tokens"]["out"] * LIST[CC["model"]][1]) / 1e6 * 0.5
                    for a in versions)
    checks_cost = sum(cost(r["usage"].get("checks", {})) for r in rows) / all_checked * n_versions
    context_cost = sum(cost(r["usage"].get("context", {})) for r in rows)
    part = Counter()
    for a in versions:
        for k, v in a.get("gate_cost", {}).items():
            part[k] += v
    total = card_cost + checks_cost + context_cost + sum(v for k, v in part.items() if k in ("trim", "hook", f"gate:{gm}"))
    per_kept = total / max(kept, 1)
    L += ["", "## Cost per card, all-in (measured: card at batch price, checks and gate at list price)", "",
          f"{n_versions} pipeline versions for {n} papers ({len(rewritten)} rewrites).", "",
          "| Part | Per paper | Per version |", "|---|---|---|",
          f"| Card, incl. rewrites (Sonnet, batch) | ${card_cost / n:.4f} | ${card_cost / n_versions:.4f} |",
          f"| Context (concepts, background) | ${context_cost / n:.4f} | |",
          f"| Span check and uncited rule | ${checks_cost / n:.4f} | ${checks_cost / n_versions:.4f} |"]
    L += [f"| {k} | ${part[k] / n:.4f} | ${part[k] / n_versions:.4f} |" for k in ("trim", "hook", f"gate:{gm}")]
    L += [f"| **All-in** | **${total / n:.4f}** | |", "",
          f"- **Per kept card: ${per_kept:.4f}** ({kept} kept of {n})",
          "- **Cards per day, average, at $25/month:** " + ", ".join(
              f"{(CAP_MONTH - t) / 30 / per_kept:.1f} with triage ${t:.0f}/month" for t in TRIAGE_MONTH),
          f"- Hook check ({CC['hook_model']}) per card version: ${part['hook'] / n_versions:.4f}"]
    # The nightly job is a Batch API job (requirements §8): run there, the checks, trim and gate
    # also cost half (the eval runs them synchronously at list price).
    batch_total = card_cost + (total - card_cost) / 2
    per_kept_b = batch_total / max(kept, 1)
    L += [f"- **With every call on the Batch API, as in the nightly job:** ${batch_total / n:.4f} per paper, "
          f"${per_kept_b:.4f} per kept card, **" + ", ".join(
              f"{(CAP_MONTH - t) / 30 / per_kept_b:.1f}" for t in TRIAGE_MONTH) +
          " cards/day** (triage $5 / $7 a month; estimated from the measured tokens)"]

    # judge: v7 and T1 on the same papers. Dropped papers get no v7 card in the feed; their final
    # (failed) version is still judged and compared, so "no regressions vs T1" covers every paper.
    kept_finals = [f for f in finals if f["outcome"]["passed"] and "judge" in f]
    kept_ids = {id(r) for r, f in zip(rows, finals) if f["outcome"]["passed"]}
    hdr = "| Criterion | First attempt | Final, all papers | Final kept cards |"
    if args.baseline:
        hdr += " T1, all papers | T1, kept papers |"
    L += ["", "## Opus judge (yes rate)", "", hdr, "|" + "---|" * (hdr.count("|") - 1)]
    for c in judge.CRITERIA:
        row = (f"| {c} | {pct(sum(a.get('judge', {}).get(c) == 'yes' for a in firsts), sum('judge' in a for a in firsts))} "
               f"| {pct(sum(f.get('judge', {}).get(c) == 'yes' for f in finals), sum('judge' in f for f in finals))} "
               f"| {pct(sum(f['judge'][c] == 'yes' for f in kept_finals), len(kept_finals))} |")
        if args.baseline:
            for ids in (None, kept_ids):
                bj = [r["baseline"]["judge"] for r in rows if "judge" in r.get("baseline", {})
                      and (ids is None or id(r) in ids)]
                row += f" {pct(sum(j[c] == 'yes' for j in bj), len(bj))} |"
        L.append(row)
    if args.baseline:
        for label, ids in (("kept v7 card", kept_ids), ("v7 card dropped by the gate", None)):
            pairs = [r["pair"] for r in rows if "pair" in r and
                     ((id(r) in ids) if ids is not None else (id(r) not in kept_ids))]
            L += ["", f"### v7 vs T1 baseline, pairwise (both orders): {len(pairs)} papers with a {label}", "",
                  "| Criterion | v7 | T1 | tie | inconsistent |", "|---|---|---|---|---|"]
            for k in judge.PAIR_KEYS:
                c = Counter(x[k] for x in pairs)
                L.append(f"| {k} | {c['v7']} | {c['t1']} | {c['tie']} | {c['inconsistent']} |")
        L.append(f"\nDropped papers ({n - len(kept_ids)}) get no card in the feed; T1 had no gate and kept every card.")
    tol = Counter(o.split(" ")[0] for f in finals for o in checks.overflows(f["parsed"], CC["word_caps"], 0.0))
    over = sum(bool(checks.overflows(f["parsed"], CC["word_caps"], CC["cap_tolerance"])) for f in finals)
    L += ["", f"Final versions, after the trim: over the bare cap {dict(tol) or 'none'} (allowed up to "
              f"+{CC['cap_tolerance']:.0%}); over the tolerance: {over}; more than {CC['max_concepts']} concepts: "
              f"{sum(len(f['parsed']['explains']) > CC['max_concepts'] for f in finals)}"]
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
