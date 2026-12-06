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


def make_ask(client, model: str, usage: dict, key: str):
    def ask(system: str, body: str, schema: dict) -> dict:
        for attempt in range(3):
            try:
                msg = client.messages.create(
                    model=model, max_tokens=16000 if model != HAIKU else 8000, system=system,
                    messages=[{"role": "user", "content": body}],
                    # this SDK version has no output_config argument yet, so send it as a raw body field
                    extra_body={"output_config": {"effort": "medium",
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
                                     key_text.split("\n\n[", 1)[0])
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
def check_attempt(client, inp: dict, msg: dict, usage: dict, gate_models: list, gate_model: str) -> dict:
    stats = Counter()
    parsed = parse.parse(msg["content"])
    first_missing = list(parsed["missing"])
    ask = make_ask(client, CC["checker_model"], usage, "checks")
    checks.span_check(ask, parsed, inp["kinds"], stats)
    checks.uncited_rule(ask, parsed, inp["kinds"], stats)
    card = parse.as_card(parsed, inp["tags"])
    shown = parse.shown(card)
    statuses = "\n".join(f"- {c}: {s}" for c, s in inp["statuses"].items()) or "(none)"
    gates = {}
    for gm in gate_models:
        key = "gate" if gm == gate_model else "gate_compare"
        gates[gm] = checks.gate(make_ask(client, gm, usage, key), shown, ce.load_reader_profile(),
                                statuses, stats if gm == gate_model else Counter())
    out = checks.outcome(parsed, gates[gate_model])
    limits = ce.limit_issues({**card, "concepts_outside_profile": [c for c, _ in parsed["explains"]]})
    return {"text": parsed["text"], "parsed_ok": not first_missing, "parsed": parsed, "card": card,
            "shown": shown, "stats": dict(stats), "gates": gates, "outcome": out, "limits": limits,
            "tokens": {"in": msg["usage"]["input_tokens"], "out": msg["usage"]["output_tokens"],
                       "stop": msg["stop_reason"]}}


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

        for n in range(1 + CC["max_rewrites"]):
            todo = [p for p in papers if len(R[p["id"]]["attempts"]) == n and
                    (n == 0 or not R[p["id"]]["attempts"][-1]["outcome"]["passed"])]
            if not todo:
                continue
            print(f"Cards, attempt {n + 1}: {len(todo)} ...")
            reqs = []
            for p in todo:
                r = R[p["id"]]
                extra = (checks.rewrite_turns(r["attempts"][-1]["text"], r["attempts"][-1]["outcome"]["reasons"])
                         if n else None)
                reqs.append({"custom_id": f"{p['id']}-a{n + 1}", "params": documents.card_params(
                    CC["model"], CC["max_tokens"], CC["effort"], r["input"]["system"], r["input"]["docs"], extra)})
            out = run_batch(client, reqs)
            for p in todo:
                r, msg = R[p["id"]], out.get(f"{p['id']}-a{n + 1}", {"error": "missing"})
                if "error" in msg:
                    print(f"  {p['id']}: card call failed ({msg['error']})")
                    continue
                add(r["usage"], "card", CC["model"], msg["usage"]["input_tokens"], msg["usage"]["output_tokens"], batch=True)
                a = check_attempt(client, r["input"], msg, r["usage"], gate_models, args.gate_model)
                r["attempts"].append(a)
                save()
                o = a["outcome"]
                print(f"  {p['id']}: {'pass' if o['passed'] else 'fail'} (faithful {o['faithful']}, "
                      f"gate {o['gate_passed']}, {len(o['reasons'])} reasons)", flush=True)

        print("Opus judge ...")
        for p in papers:
            for a in R[p["id"]]["attempts"]:
                if "judge" not in a:
                    a["judge"] = judge_card(client, p["id"], a["shown"], R[p["id"]]["usage"])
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
                if final and final["outcome"]["passed"] and "pair" not in r:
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


def report(papers, R, args) -> str:
    rows = [r for p in papers if (r := R.get(p["id"])) and r.get("attempts")]
    firsts = [r["attempts"][0] for r in rows]
    finals = [r["attempts"][-1] for r in rows]
    alls = [a for r in rows for a in r["attempts"]]
    st = Counter()
    for a in alls:
        st.update(a["stats"])
    n = len(rows)
    if not n:
        return f"# V7 eval: {args.set}\n\nNo cards yet.\n"
    kept = sum(f["outcome"]["passed"] for f in finals)
    sents = [s for a in firsts for s in a["parsed"]["sentences"]]
    cited_first = sum(bool(s["citations"]) and not s.get("inherited") for s in sents)
    L = ["# V7 eval: " + args.set, "",
         "## Pipeline", "",
         f"- Papers: {n}. Extraction: " + ", ".join(f"{k} {v}" for k, v in
                                                     Counter(r["input"]["extraction"] for r in rows).items()),
         "- Documents: commentary " + str(sum("commentary" in r["input"]["kinds"] for r in rows)) +
         f"; concepts picked {sum(len(r['input']['concepts']) for r in rows)}, background found "
         f"{sum(r['input']['background_found'] for r in rows)}",
         f"- Parse (first attempt, all fields): {pct(sum(a['parsed_ok'] for a in firsts), n)}",
         f"- Sentences cited by the writer (first attempt): {pct(cited_first, len(sents))}",
         f"- Span check (all versions): supported {st['span_supported']}, partial {st['span_partial']}, "
         f"not supported {st['span_not_supported']}, not checked {st['span_not_checked']}; "
         f"items re-asked {st['span_retried_items']}, still missing {st['span_missing_after_retry']}",
         f"- Uncited-sentence rule (all versions): uncited {st['uncited']}, took the slide's citations "
         f"{st['uncited_attached']}, deleted {st['uncited_deleted']} (fields emptied {st['field_emptied_by_rule']}); "
         f"items re-asked {st['uncited_retried_items']}",
         f"- Gate ({args.gate_model if not args.gate_compare else CC['gate_model'] + ' decides'}; all versions): "
         f"hook failed {st['gate_hook_fail']}, undefined terms {st['gate_jargon_fail']} "
         f"(terms in headlines {st['gate_headline_terms']})",
         f"- First attempt: faithful {pct(sum(a['outcome']['faithful'] for a in firsts), n)}, gate "
         f"{pct(sum(a['outcome']['gate_passed'] for a in firsts), n)}, pass {pct(sum(a['outcome']['passed'] for a in firsts), n)}",
         f"- Rewrites {sum(len(r['attempts']) > 1 for r in rows)}; kept after rewrite "
         f"{sum(len(r['attempts']) > 1 and r['attempts'][-1]['outcome']['passed'] for r in rows)}; "
         f"**kept {pct(kept, n)}, dropped {n - kept}**",
         f"- Limit checks (final versions): " + (", ".join(f"{k} {v}" for k, v in Counter(
             i.split(" ")[0] if "words" in i else i.split(":")[0] for f in finals for i in f["limits"]).items()) or "none"),
         "", "## Why cards failed (first attempt, by kind)", ""]
    kinds = Counter()
    for a in firsts:
        for reason in a["outcome"]["reasons"]:
            kinds["missing fields" if reason.startswith("Missing") else
                  "hook not readable" if reason.startswith("[hook] not readable") else
                  "undefined term" if "undefined term" in reason else
                  "not supported" if "not_supported" in reason else "not checked"] += 1
    L += [f"- {k}: {v}" for k, v in kinds.most_common()] or ["- none"]

    # cost
    parts = Counter()
    for r in rows:
        for k, u in r["usage"].items():
            parts[k] += cost(u)
    pipeline = sum(parts[k] for k in ("context", "card", "checks", "gate"))
    L += ["", "## Cost (measured; cards at batch price, checks and gate at list price, sync)", "",
          "| Part | Total | Per paper |", "|---|---|---|"]
    L += [f"| {k} | ${v:.3f} | ${v / n:.4f} |" for k, v in sorted(parts.items())]
    L += ["", f"- **All-in pipeline cost per paper** (context + card incl. rewrites + checks + gate): "
              f"${pipeline / n:.4f}; **per kept card** ${pipeline / max(kept, 1):.4f}",
          "- gate_compare, judge and baseline are evaluation costs, not pipeline costs."]

    # judge
    L += ["", "## Opus judge (yes rate)", "", "| Criterion | First attempt | Final kept cards |" +
          (" T1 baseline |" if args.baseline else ""), "|---|---|---|" + ("---|" if args.baseline else "")]
    kept_finals = [f for f in finals if f["outcome"]["passed"] and "judge" in f]
    for c in judge.CRITERIA:
        row = (f"| {c} | {pct(sum(a.get('judge', {}).get(c) == 'yes' for a in firsts), sum('judge' in a for a in firsts))} "
               f"| {pct(sum(f['judge'][c] == 'yes' for f in kept_finals), len(kept_finals))} |")
        if args.baseline:
            bj = [r["baseline"]["judge"] for r in rows if "judge" in r.get("baseline", {})]
            row += f" {pct(sum(j[c] == 'yes' for j in bj), len(bj))} |"
        L.append(row)
    if args.baseline:
        pairs = [r["pair"] for r in rows if "pair" in r]
        L += ["", f"### v7 vs T1 baseline, pairwise (both orders; {len(pairs)} papers with a kept v7 card)", "",
              "| Criterion | v7 | T1 | tie | inconsistent |", "|---|---|---|---|---|"]
        for k in judge.PAIR_KEYS:
            c = Counter(x[k] for x in pairs)
            L.append(f"| {k} | {c['v7']} | {c['t1']} | {c['tie']} | {c['inconsistent']} |")

    # gate agreement
    if any(len(a["gates"]) > 1 for a in alls):
        L += ["", "## Gate model vs Opus judge (every card version)", "",
              "| Gate model | Hook check agrees | Terms check agrees | Gate says fail, judge yes | Gate says pass, judge no | Cost (gate, list) |",
              "|---|---|---|---|---|---|"]
        for gm in GATE_MODELS:
            both = [a for a in alls if gm in a["gates"] and "judge" in a]
            hook = sum(a["gates"][gm]["hook_readable"] == (a["judge"]["hook_readable"] == "yes") for a in both)
            terms = sum((not a["gates"][gm]["undefined_terms"]) == (a["judge"]["jargon"] == "yes") for a in both)
            strict = sum(not a["gates"][gm]["passed"] and a["judge"]["hook_readable"] == "yes"
                         and a["judge"]["jargon"] == "yes" for a in both)
            lax = sum(a["gates"][gm]["passed"] and (a["judge"]["hook_readable"] == "no"
                                                     or a["judge"]["jargon"] == "no") for a in both)
            gcost = sum(cost({k: v for k, v in r["usage"].get(part, {}).items() if k.startswith(gm)})
                        for r in rows for part in ("gate", "gate_compare"))
            L.append(f"| {gm} | {pct(hook, len(both))} | {pct(terms, len(both))} | {strict} | {lax} | ${gcost:.3f} |")
    return "\n".join(L) + "\n"


if __name__ == "__main__":
    main()
