#!/usr/bin/env python3
"""
T2 Citations prototype (#19): card writing with the Citations API and a per-sentence span check.

For each paper (10 dev papers):
    1. Context: the paper's key sections, expert commentary when it exists, and concept background
       (the T1 concept step and Wikipedia leads; concept_test.py). Each is a separate plain-text
       document with citations enabled, so every citation's document_index says paper /
       commentary / background.
    2. Card (Sonnet 5.5, effort medium, Batch API) in labelled lines (HEADLINE:, LINE:, IDEA:, HOW:,
       RESULT:, CONNECTS:, QUESTIONS:, SOURCE:), parsed into the slide fields. Citations and
       structured outputs can't be combined, and JSON-only output yields few citations.
    3. Span check (Haiku): each sentence of the hook and the three content slides against its own
       cited passages: supported / partial / not_supported. Uncited sentences are flagged if they
       hold a number or a factual claim.
    4. Failure rule: a card fails on a parse error, any not_supported sentence or any uncited factual
       sentence. One rewrite (same documents, problems listed), then drop.
    A no-citations twin of every card (same inputs as one text message) gives the token delta.

Run (same setup as cards_eval.py)
    python citations_test.py            # batch, then checks, then a rewrite batch for failures
    python citations_test.py --render   # rebuild the report from saved results; no API calls

Output (eval/out/, gitignored)
    t2_cards.json   raw responses with citations, parsed cards, checks, tokens
    t2_report.md    per card and totals: parse, citation coverage, span-check rate, failures, cost
    *_r2            the same for --round 2: paper metadata as its own citable document, and the
                    output format asks for a citation on every sentence, the hook included
"""

import argparse
import json
import re
import sys
import time

import yaml

import cards_eval as ce
import concept_test as ct
import context_test as cx

T2_IDS = ["d01", "d02", "d03", "d04", "d05", "d07", "d09", "d11", "d13", "d15"]
RESULTS = ce.OUT / "t2_cards.json"
PROMPT = ce.HERE / "variants" / "v5_concepts.txt"
BATCH_DISCOUNT = 0.5
FIELDS = ["HEADLINE", "LINE", "IDEA", "HOW", "RESULT", "CONNECTS", "QUESTIONS", "SOURCE"]
CHECKED = ["HEADLINE", "LINE", "IDEA", "HOW", "RESULT"]   # claims; the doors slide is checked by eye
OUTLETS = {"quantamagazine.org": "Quanta Magazine", "spectrum.ieee.org": "IEEE Spectrum",
           "physics.aps.org": "APS Physics", "physicsworld.com": "Physics World"}

LINES_FORMAT = """OUTPUT FORMAT
Write the card as labelled lines, one field per line, each on a single line, in this order and
with nothing before or after:
HEADLINE: <headline>
LINE: <line>
IDEA: <idea slide>
HOW: <how slide>
RESULT: <result slide>
CONNECTS: <3-4 topics, separated by " ; ">
QUESTIONS: <2-3 open questions, separated by " | ">
SOURCE: <source line>
Every sentence about the paper, the commentary or a concept must be supported by the documents."""
# Round 2: every sentence cites, the hook included; the evidence level cites the metadata document.
LINES_FORMAT_R2 = LINES_FORMAT + """
Cite every sentence, the HEADLINE and LINE included. State the evidence level only as the PAPER
METADATA document gives it."""
ROUND = 1

DOCS_NOTE = """DOCUMENTS
The paper's key sections, the expert commentary (when there is one) and the BACKGROUND texts are
separate documents. Use the commentary for framing and why the work matters, and attribute any
opinion to it; claims about the paper still trace to the paper."""

SPAN_SYSTEM = """You check sentences of a science card against the passages each one cites. For \
every item: "supported" if everything the sentence states is in its passages or follows directly \
from them; "partial" if part is supported and part is not; "not_supported" if its main claim is \
not in the passages. Judge only against the passages given for that sentence."""

FACT_SYSTEM = """For each sentence of a science card, say whether it makes a factual claim (a \
statement about what a paper did or found, a number, or a statement about the world that could \
be true or false). Framing, questions and transitions without such a claim are not factual."""

S = ct.STR
SPAN_SCHEMA = ct.obj({"items": {"type": "array", "items": ct.obj(
    {"index": {"type": "integer"}, "reason": S,
     "verdict": {"type": "string", "enum": ["supported", "partial", "not_supported"]}})}})
FACT_SCHEMA = ct.obj({"items": {"type": "array", "items": ct.obj(
    {"index": {"type": "integer"}, "reason": S, "factual": {"type": "boolean"}})}})


# ---------------------------------------------------------------------------
# Inputs
# ---------------------------------------------------------------------------
def commentary_for(p: dict) -> tuple[str | None, str]:
    url = p.get("coverage")
    if not url:
        return None, ""
    outlet = next((o for d, o in OUTLETS.items() if d in url), "expert commentary")
    text = cx.load_commentary({"id": p["id"], "commentary": {"url": url, "outlet": outlet, "date": ""}})
    return text, outlet


def documents(p: dict, data: dict, commentary: str | None, outlet: str, bg: list) -> tuple[list, list]:
    """Document blocks with citations, and the kind of each (by document_index)."""
    m = data["meta"]
    sections, _ = ce.key_sections(data["text"])
    paper = (f"ABSTRACT\n{m['abstract']}\n\n" if m["abstract"] else "") + sections
    context = (f"Title: {m['title']}. Authors: {m['authors']}. First posted: {m['published']}. "
               f"Journal reference: {m['journal_ref'] or 'none listed'}. Feed field: {p['field']}.")
    doc = lambda title, text, ctx=None: {
        "type": "document", "source": {"type": "text", "media_type": "text/plain", "data": text},
        "title": title, **({"context": ctx} if ctx else {}), "citations": {"enabled": True}}
    if ROUND == 1:
        docs, kinds = [doc(f"PAPER: {m['title']}", paper, context)], ["paper"]
    else:   # metadata as its own citable document, so the evidence level can carry a citation
        meta = (f"Title: {m['title']}\nAuthors: {m['authors']}\nFirst posted on arXiv: {m['published']}\n"
                f"Journal reference: {m['journal_ref'] or 'none listed; a preprint unless the text shows publication'}")
        docs, kinds = [doc(f"PAPER: {m['title']}", paper), doc("PAPER METADATA", meta)], ["paper", "metadata"]
    if commentary:
        docs.append(doc(f"EXPERT COMMENTARY ({outlet})", commentary))
        kinds.append("commentary")
    for b in bg:
        if b["source"]:
            docs.append(doc(f"BACKGROUND: {b['concept']} (Wikipedia: {b['source']['title']})", b["source"]["text"]))
            kinds.append("background")
    return docs, kinds


def system_prompt() -> str:
    ce.PROMPT_FILE = PROMPT
    card = ce.PROMPT_FILE.read_text(encoding="utf-8").replace("{READER_PROFILE}", ce.load_reader_profile())
    return card + "\n\n" + DOCS_NOTE + "\n\n" + (LINES_FORMAT if ROUND == 1 else LINES_FORMAT_R2)


def params(system: str, docs: list, extra: list | None = None) -> dict:
    content = docs + [{"type": "text", "text": "Write the card for this paper."}]
    return {"model": ce.MODEL, "max_tokens": ce.MAX_TOKENS, "system": system,
            "messages": [{"role": "user", "content": content}] + (extra or []),
            "output_config": {"effort": "medium"}}


def plain_params(system: str, docs: list) -> dict:
    """The no-citations twin: the same documents pasted as one text message."""
    text = "\n\n".join(f"[{d['title']}]\n{d.get('context', '')}\n{d['source']['data']}" for d in docs)
    return {"model": ce.MODEL, "max_tokens": ce.MAX_TOKENS, "system": system,
            "messages": [{"role": "user", "content": text + "\n\nWrite the card for this paper."}],
            "output_config": {"effort": "medium"}}


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------
LABEL_RE = re.compile(r"^[ \t*#]*(" + "|".join(FIELDS) + r")[ \t*]*:[ \t*]*", re.M)
SENT_RE = re.compile(r"(?<=[.!?])[\"”')\]]?\s+(?=[A-Z0-9\"“(])")


def parse(blocks: list) -> dict:
    """Labelled lines -> fields -> sentences, each with the citations of the text it overlaps."""
    text, spans = "", []
    for b in blocks:
        if b["type"] != "text":
            continue
        spans.append((len(text), len(text) + len(b["text"]), b.get("citations") or []))
        text += b["text"]
    labels = list(LABEL_RE.finditer(text))
    fields = {}
    for i, m in enumerate(labels):
        end = labels[i + 1].start() if i + 1 < len(labels) else len(text)
        fields.setdefault(m.group(1), (m.end(), end))
    missing = [f for f in FIELDS if f not in fields]
    out = {"text": text, "missing": missing, "fields": {}, "sentences": []}
    for f, (s, e) in fields.items():
        body = text[s:e].strip()
        out["fields"][f] = body
        if f not in CHECKED:
            continue
        start = s + (len(text[s:e]) - len(text[s:e].lstrip()))
        pos = start
        for sent in SENT_RE.split(body):
            a = text.index(sent, pos)
            b = a + len(sent)
            pos = b
            cites = [c for (x, y, cs) in spans if x < b and y > a for c in cs]
            out["sentences"].append({"field": f, "text": sent, "citations": cites})
    return out


def as_card(p: dict, parsed: dict) -> dict:
    """The parsed fields in the JSON card shape, for limit checks and rendering."""
    f = parsed["fields"]
    return {"tags": {"field": p["field"]}, "hook": {"headline": f.get("HEADLINE", ""), "line": f.get("LINE", "")},
            "idea": f.get("IDEA", ""), "how": f.get("HOW", ""), "result": f.get("RESULT", ""),
            "doors": {"connects_to": [x.strip() for x in f.get("CONNECTS", "").split(";") if x.strip()],
                      "open_questions": [x.strip() for x in f.get("QUESTIONS", "").split("|") if x.strip()],
                      "source": f.get("SOURCE", "")}}


# ---------------------------------------------------------------------------
# Checks
# ---------------------------------------------------------------------------
def check(client, parsed: dict, kinds: list, usage: dict) -> dict:
    sents = parsed["sentences"]
    cited = [(i, s) for i, s in enumerate(sents) if s["citations"]]
    uncited = [(i, s) for i, s in enumerate(sents) if not s["citations"]]
    verdicts, factual = {}, {}
    if cited:
        body = "\n\n".join(
            f"ITEM {i}\nSENTENCE: {s['text']}\nPASSAGES:\n" + "\n".join(
                f"- ({kinds[c['document_index']]}) {c['cited_text'].strip()}" for c in s["citations"])
            for i, s in cited)
        for v in ct.helper(client, SPAN_SYSTEM, body, SPAN_SCHEMA, usage)["items"]:
            verdicts[v["index"]] = v
    if uncited:
        body = "\n".join(f"ITEM {i}: {s['text']}" for i, s in uncited)
        for v in ct.helper(client, FACT_SYSTEM, body, FACT_SCHEMA, usage)["items"]:
            factual[v["index"]] = v
    for i, s in enumerate(sents):
        s["kinds"] = sorted({kinds[c["document_index"]] for c in s["citations"]})
        if s["citations"]:
            v = verdicts.get(i, {"verdict": "not_checked", "reason": "missing from the checker's answer"})
            s["verdict"], s["reason"] = v["verdict"], v["reason"]
        else:
            f = factual.get(i, {"factual": True, "reason": "missing from the checker's answer"})
            s["factual"] = bool(re.search(r"\d", s["text"])) or f["factual"]
            s["verdict"], s["reason"] = ("uncited_factual" if s["factual"] else "uncited_ok"), f["reason"]
    problems = [s for s in sents if s["verdict"] in ("not_supported", "uncited_factual", "not_checked")]
    return {"failed": bool(parsed["missing"]) or bool(problems), "problems": problems}


# ---------------------------------------------------------------------------
# Batch
# ---------------------------------------------------------------------------
def run_batch(client, requests_: list) -> dict:
    batch = client.messages.batches.create(requests=requests_)
    print(f"  batch {batch.id}: {len(requests_)} requests", flush=True)
    while client.messages.batches.retrieve(batch.id).processing_status != "ended":
        time.sleep(30)
    out = {}
    for r in client.messages.batches.results(batch.id):
        if r.result.type == "succeeded":
            out[r.custom_id] = r.result.message.model_dump()
        else:
            out[r.custom_id] = {"error": r.result.type}
            print(f"  {r.custom_id} failed: {r.result.type}")
    return out


def tokens(msg: dict) -> dict:
    u = msg["usage"]
    return {"in": u["input_tokens"], "out": u["output_tokens"], "stop": msg["stop_reason"]}


def sonnet_cost(t: dict) -> float:
    return (t["in"] * 2.0 + t["out"] * 10.0) / 1e6 * BATCH_DISCOUNT


# ---------------------------------------------------------------------------
def evaluate(client, p, msg, kinds) -> dict:
    usage = {}
    parsed = parse(msg["content"])
    result = check(client, parsed, kinds, usage)
    return {"tokens": tokens(msg), "parsed": parsed, "check": result, "haiku": usage}


def rewrite_turns(attempt: dict) -> list:
    problems = "\n".join(f"- [{s['field']}] \"{s['text']}\": {s['verdict']} ({s['reason']})"
                         for s in attempt["check"]["problems"])
    missing = attempt["parsed"]["missing"]
    note = (f"Missing fields: {', '.join(missing)}.\n" if missing else "") + problems
    return [{"role": "assistant", "content": attempt["parsed"]["text"]},
            {"role": "user", "content": "These sentences failed the source check:\n" + note +
             "\n\nRewrite the whole card in the same labelled-line format. Every sentence about the paper, "
             "the commentary or a concept must be supported by the documents; drop what isn't."}]


def report(papers, R) -> str:
    rows, lines = [], []
    tot = {"cards": 0, "parsed": 0, "facts": 0, "cited_facts": 0, "checked": 0, "supported": 0,
           "partial": 0, "first_pass": 0, "final_pass": 0, "dropped": 0, "cite_cost": 0.0,
           "plain_cost": 0.0, "haiku_cost": 0.0, "kinds": {}}
    for p in papers:
        r = R.get(p["id"])
        if not r:
            continue
        a = r["attempts"]
        first, last = a[0], a[-1]
        tot["cards"] += 1
        tot["parsed"] += not first["parsed"]["missing"]
        for s in first["parsed"]["sentences"]:
            fact = bool(s["citations"]) or s.get("factual")
            tot["facts"] += bool(fact)
            tot["cited_facts"] += bool(s["citations"])
            if s["citations"]:
                tot["checked"] += 1
                tot["supported"] += s["verdict"] == "supported"
                tot["partial"] += s["verdict"] == "partial"
            for k in s.get("kinds", []):
                tot["kinds"].setdefault(s["field"], {}).setdefault(k, 0)
                tot["kinds"][s["field"]][k] += 1
        tot["first_pass"] += not first["check"]["failed"]
        tot["final_pass"] += not last["check"]["failed"]
        tot["dropped"] += last["check"]["failed"]
        tot["cite_cost"] += sum(sonnet_cost(x["tokens"]) for x in a)
        tot["plain_cost"] += sonnet_cost(r["plain"])
        tot["haiku_cost"] += sum(ct.cost(x["haiku"]) for x in a) + ct.cost(r.get("context_usage", {}))
        t, pt = first["tokens"], r["plain"]
        rows.append(f"| {p['id']} | {', '.join(r['kinds'])} | {'ok' if not first['parsed']['missing'] else 'missing ' + ','.join(first['parsed']['missing'])} "
                    f"| {sum(bool(s['citations']) for s in first['parsed']['sentences'])}/{len(first['parsed']['sentences'])} "
                    f"| {sum(s['verdict'] == 'supported' for s in first['parsed']['sentences'])} "
                    f"| {len(first['check']['problems'])} | {'pass' if not first['check']['failed'] else 'fail'} "
                    f"| {'-' if len(a) == 1 else ('pass' if not last['check']['failed'] else 'dropped')} "
                    f"| {t['in']} / {t['out']} | {pt['in']} / {pt['out']} |")
        for s in first["check"]["problems"]:
            lines.append(f"- **{p['id']} {s['field']}** ({s['verdict']}): \"{s['text']}\"  \n  {s['reason']}")
        for s in first["parsed"]["sentences"]:
            if s["verdict"] == "partial":
                lines.append(f"- {p['id']} {s['field']} (partial): \"{s['text']}\"  \n  {s['reason']}")
    n = tot["cards"]
    pct = lambda a, b: f"{a}/{b} = {a / b:.0%}" if b else "n/a"
    head = [
        "| Paper | Documents | Parse | Cited sentences | Supported | Problems | First pass | After rewrite | Tokens with citations (in/out) | Without (in/out) |",
        "|---|---|---|---|---|---|---|---|---|---|"] + rows
    summary = [
        f"- Parse success (first attempt): {pct(tot['parsed'], n)}",
        f"- Factual sentences cited: {pct(tot['cited_facts'], tot['facts'])} (target >= 95%)",
        f"- Span check, cited sentences: supported {pct(tot['supported'], tot['checked'])}, partial {tot['partial']}",
        f"- Cards passing first time: {pct(tot['first_pass'], n)}; after one rewrite: {pct(tot['final_pass'], n)}; dropped {tot['dropped']}",
        f"- Sonnet cost (batch): with citations ${tot['cite_cost']:.2f} (incl. rewrites), "
        f"no-citations twin ${tot['plain_cost']:.2f}; Haiku context + checks ${tot['haiku_cost']:.2f}",
        "- Citations by field and document kind: " + "; ".join(
            f"{f}: " + ", ".join(f"{k} {c}" for k, c in sorted(v.items())) for f, v in tot["kinds"].items()),
    ]
    return "\n".join(["### Summary", *summary, "", "### Per card", *head, "", "### Problems and partials (first attempt)", *lines])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--render", action="store_true", help="rebuild the report from saved results")
    ap.add_argument("--round", type=int, default=1, choices=[1, 2],
                    help="2: paper metadata as a citable document, and every sentence must cite")
    args = ap.parse_args()
    global ROUND, RESULTS
    ROUND = args.round
    if ROUND == 2:
        RESULTS = ce.OUT / "t2_cards_r2.json"
    sys.stdout.reconfigure(encoding="utf-8")
    dev = {p["id"]: p for p in yaml.safe_load(ce.SETS_FILE.read_text(encoding="utf-8"))["dev"]}
    papers = [dev[i] for i in T2_IDS]
    R = json.loads(RESULTS.read_text(encoding="utf-8")) if RESULTS.exists() else {}

    if not args.render:
        client = ce.anthropic.Anthropic()
        system = system_prompt()
        inputs = {}
        print("Context (paper, commentary, concept background) ...")
        for p in papers:
            data = ce.load_paper(p)
            usage = {}
            commentary, outlet = commentary_for(p)
            concepts = ct.helper(client, ct.CONCEPTS_SYSTEM.format(profile=ce.load_reader_profile()),
                                 f"Title: {data['meta']['title']}\n\nABSTRACT\n{data['meta']['abstract']}\n\n"
                                 f"INTRODUCTION\n{ct.intro_text(data)}", ct.CONCEPTS_SCHEMA, usage)["concepts"]
            bg = ct.background_for(client, data["meta"]["title"], concepts, usage)
            docs, kinds = documents(p, data, commentary, outlet, bg)
            inputs[p["id"]] = (docs, kinds, usage)
            print(f"  {p['id']} documents: {', '.join(kinds)}", flush=True)

        print("Batch 1: cards with citations + no-citations twins ...")
        reqs = [{"custom_id": f"cite-{pid}", "params": params(system, d)} for pid, (d, _, _) in inputs.items()]
        reqs += [{"custom_id": f"plain-{pid}", "params": plain_params(system, d)} for pid, (d, _, _) in inputs.items()]
        out = run_batch(client, reqs)
        for p in papers:
            pid = p["id"]
            docs, kinds, usage = inputs[pid]
            msg = out.get(f"cite-{pid}", {})
            if "error" in msg or not msg:
                print(f"  {pid}: no card ({msg.get('error')})")
                continue
            first = evaluate(client, p, msg, kinds)
            R[pid] = {"kinds": kinds, "context_usage": usage, "attempts": [first],
                      "plain": tokens(out[f"plain-{pid}"]), "plain_text": "".join(
                          b.get("text", "") for b in out[f"plain-{pid}"]["content"])}
            print(f"  {pid}: {'fail' if first['check']['failed'] else 'pass'} "
                  f"({len(first['check']['problems'])} problems, missing {first['parsed']['missing']})", flush=True)
        RESULTS.write_text(json.dumps(R, indent=2), encoding="utf-8")

        failed = [pid for pid in R if pid in inputs and len(R[pid]["attempts"]) == 1 and R[pid]["attempts"][0]["check"]["failed"]]
        if failed:
            print(f"Batch 2: one rewrite for {', '.join(failed)} ...")
            out = run_batch(client, [{"custom_id": f"rewrite-{pid}", "params": params(
                system, inputs[pid][0], rewrite_turns(R[pid]["attempts"][0]))} for pid in failed])
            for pid in failed:
                msg = out.get(f"rewrite-{pid}", {})
                if "error" in msg or not msg:
                    continue
                again = evaluate(client, dev[pid], msg, inputs[pid][1])
                R[pid]["attempts"].append(again)
                print(f"  {pid}: rewrite {'fail -> dropped' if again['check']['failed'] else 'pass'}", flush=True)
            RESULTS.write_text(json.dumps(R, indent=2), encoding="utf-8")

    path = ce.OUT / ("t2_report.md" if ROUND == 1 else "t2_report_r2.md")
    path.write_text(report(papers, R), encoding="utf-8")
    print(f"\nWrote {path}")


if __name__ == "__main__":
    main()
