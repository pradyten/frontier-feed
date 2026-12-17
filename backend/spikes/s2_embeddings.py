#!/usr/bin/env python3
"""
Spike S2 (#3): Semantic Scholar's precomputed SPECTER2 embeddings vs a local model.

Questions (architecture-brief S2): near-duplicate detection (preprint vs journal version),
related-paper retrieval, coverage of brand-new papers in Semantic Scholar, and CPU cost.

Runs on a GitHub-hosted runner (.github/workflows/spike-s2-embeddings.yml on the spike branch),
because the dev sandbox can't reach Hugging Face, arXiv or Semantic Scholar. Paper text is fetched
at run time into the runner's temp folder and never uploaded or committed. Only aggregate numbers
leave the runner (as workflow annotations). No API key is used: Semantic Scholar is called
unauthenticated, a few batch calls in total.

Steps (each a subcommand, so each model runs in its own process and venv):
    fetch  --out DIR                      arXiv + Crossref metadata -> DIR/data.json; S2 coverage
    embed  --model NAME --data DIR        one model -> DIR/vec_NAME.npy + DIR/time_NAME.json
    s2vec  --data DIR                     S2 specter_v2 vectors for covered papers -> DIR/vec_s2api.npy
    score  --data DIR                     metrics for every vec_*.npy -> annotations + summary

Data sets (all public metadata):
    topic  newest papers, 8 arXiv primary categories x 40 (same-topic vs different-topic)
    recent papers submitted 14-21 days ago, 8 x 15 (S2 coverage by age; S2-vs-local agreement)
    dupA / dupJ  arXiv preprints from Jan 2024 with a journal DOI, paired with the journal's own
           abstract from Crossref (near-duplicates: preprint vs published version)
    journal_new  Crossref journal articles created 3-10 days ago (S2 coverage only; not embedded)
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

UA = "frontier-feed/0.1 (personal research tool; +https://github.com/pradyten/frontier-feed)"
ATOM = "{http://www.w3.org/2005/Atom}"
ARX = "{http://arxiv.org/schemas/atom}"

TOPIC_CATS = ["cs.LG", "cs.CL", "cs.RO", "quant-ph", "cond-mat.mtrl-sci", "astro-ph.CO",
              "math.NT", "q-bio.BM"]
DUP_CATS = ["quant-ph", "cond-mat.mtrl-sci", "astro-ph.GA", "physics.optics", "cs.RO",
            "math.NT", "q-bio.BM", "cond-mat.str-el"]


def note(title: str, obj) -> None:
    """A workflow annotation: the only way results leave the runner (numbers only)."""
    msg = json.dumps(obj, separators=(",", ":")) if not isinstance(obj, str) else obj
    print(f"::notice title={title}::{msg}", flush=True)


def get(url: str, data: bytes | None = None, headers: dict | None = None, tries: int = 6,
        timeout: int = 60) -> bytes:
    h = {"User-Agent": UA, **(headers or {})}
    delay = 3.0
    for i in range(tries):
        try:
            req = urllib.request.Request(url, data=data, headers=h)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise
            if i == tries - 1:
                raise
            print(f"  retry {i + 1} after HTTP {e.code} ({urllib.parse.urlsplit(url).netloc})",
                  flush=True)
        except (urllib.error.URLError, TimeoutError) as e:
            if i == tries - 1:
                raise
            print(f"  retry {i + 1} after {type(e).__name__}", flush=True)
        time.sleep(delay)
        delay = min(delay * 2, 60)
    raise RuntimeError("unreachable")


# ---------------------------------------------------------------- fetch

def arxiv_query(q: str, n: int, sort: bool = True) -> list[dict]:
    params = {"search_query": q, "start": 0, "max_results": n}
    if sort:
        params |= {"sortBy": "submittedDate", "sortOrder": "descending"}
    url = "https://export.arxiv.org/api/query?" + urllib.parse.urlencode(params)
    root = ET.fromstring(get(url))
    time.sleep(3.5)                      # arXiv API: one request every 3 seconds
    out = []
    for e in root.findall(f"{ATOM}entry"):
        aid = e.findtext(f"{ATOM}id", "").rsplit("/abs/", 1)[-1]
        aid = re.sub(r"v\d+$", "", aid)
        pc = e.find(f"{ARX}primary_category")
        out.append({
            "arxiv_id": aid,
            "title": " ".join(e.findtext(f"{ATOM}title", "").split()),
            "abstract": " ".join(e.findtext(f"{ATOM}summary", "").split()),
            "cat": pc.get("term") if pc is not None else "",
            "published": e.findtext(f"{ATOM}published", "")[:10],
            "doi": (e.findtext(f"{ARX}doi") or "").strip().lower() or None,
        })
    return out


def strip_jats(s: str) -> str:
    s = re.sub(r"<[^>]+>", " ", s)
    s = " ".join(s.split())
    return re.sub(r"^(abstract|summary)\s*[:.]?\s*", "", s, flags=re.I)


def crossref_work(doi: str) -> dict | None:
    try:
        raw = get("https://api.crossref.org/works/" + urllib.parse.quote(doi), tries=3)
    except Exception:
        return None
    return json.loads(raw).get("message")


def fetch(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    today = dt.date.today()
    items: list[dict] = []

    for cat in TOPIC_CATS:
        got = [p for p in arxiv_query(f"cat:{cat}", 80) if p["cat"] == cat][:40]
        items += [p | {"set": "topic"} for p in got]
        print(f"topic {cat}: {len(got)}", flush=True)

    lo, hi = (today - dt.timedelta(days=21)).strftime("%Y%m%d"), \
        (today - dt.timedelta(days=14)).strftime("%Y%m%d")
    for cat in TOPIC_CATS:
        got = [p for p in arxiv_query(f"cat:{cat} AND submittedDate:[{lo}0000 TO {hi}2359]", 40)
               if p["cat"] == cat][:15]
        items += [p | {"set": "recent"} for p in got]

    pairs = 0
    for cat in DUP_CATS:
        got = [p for p in arxiv_query(
            f"cat:{cat} AND submittedDate:[202401080000 TO 202402152359]", 150)
            if p["cat"] == cat and p["doi"] and "arxiv" not in p["doi"]]
        kept = 0
        for p in got:
            if kept >= 25:
                break
            w = crossref_work(p["doi"])
            time.sleep(0.2)
            if not w or w.get("type") != "journal-article":
                continue
            ab = strip_jats(w.get("abstract") or "")
            if len(ab) < 300:
                continue
            title = " ".join((w.get("title") or [""])[0].split())
            pid = f"pair{pairs}"
            items.append(p | {"set": "dupA", "pair": pid})
            items.append({"set": "dupJ", "pair": pid, "cat": p["cat"], "doi": p["doi"],
                          "arxiv_id": None, "title": title or p["title"], "abstract": ab,
                          "published": "-".join(str(x) for x in
                                                (w.get("issued", {}).get("date-parts") or [[0]])[0])})
            pairs += 1
            kept += 1
        print(f"dup {cat}: {len(got)} with DOI, {kept} pairs with a journal abstract", flush=True)

    # New journal articles, S2 coverage only (DOIs, not embedded)
    f = (f"from-created-date:{today - dt.timedelta(days=10)},"
         f"until-created-date:{today - dt.timedelta(days=3)},type:journal-article,has-abstract:true")
    raw = get("https://api.crossref.org/works?" + urllib.parse.urlencode(
        {"filter": f, "sample": 100, "select": "DOI,created"}))
    jn = [{"set": "journal_new", "doi": w["DOI"].lower(),
           "published": w["created"]["date-time"][:10]}
          for w in json.loads(raw)["message"]["items"]]

    (out / "data.json").write_text(json.dumps({"items": items, "journal_new": jn}))
    note("S2 spike: data", {
        "topic": sum(i["set"] == "topic" for i in items),
        "recent": sum(i["set"] == "recent" for i in items),
        "dup_pairs": pairs, "journal_new": len(jn), "date": str(today)})

    s2_coverage(out, items, jn)


def s2_batch(ids: list[str], fields: str) -> list[dict | None]:
    res: list[dict | None] = []
    for k in range(0, len(ids), 100):        # 100 per call keeps responses far under 10 MB
        body = json.dumps({"ids": ids[k:k + 100]}).encode()
        raw = get("https://api.semanticscholar.org/graph/v1/paper/batch?fields=" + fields,
                  data=body, headers={"Content-Type": "application/json"}, tries=8)
        res += json.loads(raw)
        time.sleep(2)
    return res


def s2_coverage(out: Path, items: list[dict], jn: list[dict]) -> None:
    today = dt.date.today()
    fields = "paperId,externalIds,embedding.specter_v2"
    arx = [i for i in items if i["set"] in ("topic", "recent", "dupA")]
    jrn = [i for i in items if i["set"] == "dupJ"] + jn
    try:
        r_arx = s2_batch([f"ARXIV:{i['arxiv_id']}" for i in arx], fields)
        r_jrn = s2_batch([f"DOI:{i['doi']}" for i in jrn], fields)
    except Exception as e:                    # report, don't hide
        note("S2 spike: S2 unreachable", f"{type(e).__name__}: {e}"[:300])
        return

    vecs: dict[str, list[float]] = {}
    paper_ids: dict[str, str] = {}
    stats: dict[str, dict] = {}

    def bucket(i: dict) -> str:
        if i["set"] in ("topic",):
            age = (today - dt.date.fromisoformat(i["published"])).days
            return "arxiv_age_0_2d" if age <= 2 else ("arxiv_age_3_7d" if age <= 7 else
                                                       "arxiv_age_8_13d")
        return {"recent": "arxiv_age_14_21d", "dupA": "arxiv_2024", "dupJ": "journal_2024",
                "journal_new": "journal_age_3_10d"}[i["set"]]

    for i, r in list(zip(arx, r_arx)) + list(zip(jrn, r_jrn)):
        b = bucket(i)
        s = stats.setdefault(b, {"n": 0, "found": 0, "specter_v2": 0})
        s["n"] += 1
        if r:
            s["found"] += 1
            key = i.get("arxiv_id") if i["set"] != "dupJ" else "J:" + i["pair"]
            if i["set"] == "dupA":
                paper_ids["A:" + i["pair"]] = r.get("paperId")
            if i["set"] == "dupJ":
                paper_ids["J:" + i["pair"]] = r.get("paperId")
            emb = (r.get("embedding") or {})
            v = emb.get("vector")
            if v:
                s["specter_v2"] += 1
                s.setdefault("model", emb.get("model"))
                s.setdefault("dim", len(v))
                if i["set"] in ("topic", "recent", "dupA"):
                    vecs[i["arxiv_id"]] = v
    same = sum(1 for k, v in paper_ids.items() if k.startswith("A:") and v
               and paper_ids.get("J:" + k[2:]) == v)
    both = sum(1 for k, v in paper_ids.items() if k.startswith("A:") and v
               and paper_ids.get("J:" + k[2:]))
    note("S2 spike: S2 coverage", {"buckets": stats,
                                   "dup_pairs_same_S2_paper": f"{same}/{both}"})
    # S2 vectors stay on the runner (S2 data licence); only metrics computed from them leave it.
    (out / "s2_vectors.json").write_text(json.dumps(vecs))


# ---------------------------------------------------------------- embed

def text_for(model: str, it: dict, sep: str = "[SEP]") -> str:
    t, a = it["title"], it["abstract"]
    if model == "specter2":
        return t + sep + a
    if model == "specter3_small":
        return f"Title: {t}\n\nAbstract: {a}"
    return f"{t}. {a}"


def rss_kb() -> int:
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def dir_mb(p: Path) -> float:
    return round(sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) / 1e6, 1)


def embed(model: str, data: Path, threads: int) -> None:
    import numpy as np
    items = [i for i in json.loads((data / "data.json").read_text())["items"]]
    t0 = time.perf_counter()
    if model == "potion8m":
        from model2vec import StaticModel
        m = StaticModel.from_pretrained("minishlab/potion-base-8M")
        enc = lambda xs: m.encode(xs)                                            # noqa: E731
        texts = [text_for(model, i) for i in items]
    else:
        import torch
        torch.set_num_threads(threads)
        if model == "specter2":
            from adapters import AutoAdapterModel
            from transformers import AutoTokenizer
            tok = AutoTokenizer.from_pretrained("allenai/specter2_base")
            m = AutoAdapterModel.from_pretrained("allenai/specter2_base")
            m.load_adapter("allenai/specter2", source="hf", load_as="specter2", set_active=True)
            m.eval()

            def enc(xs, bs=16):
                outs = []
                for k in range(0, len(xs), bs):
                    b = tok(xs[k:k + bs], padding=True, truncation=True, max_length=512,
                            return_tensors="pt", return_token_type_ids=False)
                    with torch.inference_mode():
                        outs.append(m(**b).last_hidden_state[:, 0, :].numpy())
                return np.concatenate(outs)
            texts = [text_for(model, i, tok.sep_token) for i in items]
        else:
            from sentence_transformers import SentenceTransformer
            name = {"specter3_small": "allenai/specter3-small",
                    "granite_small_r2": "ibm-granite/granite-embedding-small-english-r2"}[model]
            kw = {"model_kwargs": {"attn_implementation": "eager"}} \
                if model == "specter3_small" else {}
            m = SentenceTransformer(name, device="cpu", **kw)
            m.max_seq_length = 512
            enc = lambda xs: m.encode(xs, batch_size=16, convert_to_numpy=True)  # noqa: E731
            texts = [text_for(model, i) for i in items]
    load_s = time.perf_counter() - t0
    enc(texts[:8])                                                               # warm-up
    t1 = time.perf_counter()
    c1 = time.process_time()
    V = np.asarray(enc(texts), dtype=np.float32)
    wall = time.perf_counter() - t1
    cpu = time.process_time() - c1
    np.save(data / f"vec_{model}.npy", V)
    hf = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface"))
    info = {"model": model, "n": len(texts), "dim": int(V.shape[1]), "threads": threads,
            "load_s": round(load_s, 1), "ms_per_paper_wall": round(1000 * wall / len(texts), 1),
            "ms_per_paper_cpu": round(1000 * cpu / len(texts), 1),
            "peak_rss_mb": round(rss_kb() / 1024), "hf_cache_mb": dir_mb(hf)}
    (data / f"time_{model}.json").write_text(json.dumps(info))
    note(f"S2 spike: timing {model}", info)


def s2vec(data: Path) -> None:
    import numpy as np
    items = json.loads((data / "data.json").read_text())["items"]
    p = data / "s2_vectors.json"
    vecs = json.loads(p.read_text()) if p.exists() else {}
    dim = next((len(v) for v in vecs.values()), 768)
    V = np.full((len(items), dim), np.nan, dtype=np.float32)
    for k, it in enumerate(items):
        v = vecs.get(it.get("arxiv_id") or "") if it["set"] != "dupJ" else None
        if v:
            V[k] = v
    np.save(data / "vec_s2api.npy", V)


# ---------------------------------------------------------------- score

def score(data: Path) -> None:
    import numpy as np
    items = json.loads((data / "data.json").read_text())["items"]
    sets = np.array([i["set"] for i in items])
    cats = np.array([i["cat"] for i in items])

    def norm(V):
        return V / np.linalg.norm(V, axis=1, keepdims=True)

    def auc(pos, neg):
        # probability a random positive pair scores above a random negative pair
        allv = np.concatenate([pos, neg])
        ranks = allv.argsort().argsort() + 1
        return float((ranks[:len(pos)].sum() - len(pos) * (len(pos) + 1) / 2)
                     / (len(pos) * len(neg)))

    def topic_metrics(V, idx):
        X = norm(V[idx])
        S = X @ X.T
        np.fill_diagonal(S, -np.inf)
        c = cats[idx]
        top5 = np.argsort(-S, axis=1)[:, :5]
        p5 = float((c[top5] == c[:, None]).mean())
        iu = np.triu_indices(len(idx), 1)
        same = (c[:, None] == c[None, :])[iu]
        sv = S[iu]
        return {"n": len(idx), "p_at_5_same_cat": round(p5, 3),
                "auc_same_vs_diff": round(auc(sv[same], sv[~same]), 3),
                "mean_cos_same": round(float(sv[same].mean()), 3),
                "mean_cos_diff": round(float(sv[~same].mean()), 3)}

    pairs = sorted({i["pair"] for i in items if i["set"] == "dupA"})
    ia = [next(k for k, i in enumerate(items) if i["set"] == "dupA" and i["pair"] == p)
          for p in pairs]
    ij = [next(k for k, i in enumerate(items) if i["set"] == "dupJ" and i["pair"] == p)
          for p in pairs]

    def words(s):
        return set(re.findall(r"[a-z0-9]+", s.lower()))
    jac = np.array([len(words(items[a]["abstract"]) & words(items[j]["abstract"]))
                    / max(1, len(words(items[a]["abstract"]) | words(items[j]["abstract"])))
                    for a, j in zip(ia, ij)])
    rewritten = jac < 0.6

    def dup_metrics(V):
        X = norm(V)
        A, J = X[ia], X[ij]
        S = A @ J.T                                  # preprint i vs every journal abstract
        top1 = float((S.argmax(1) == np.arange(len(ia))).mean())
        # harder: nearest neighbour over every other text in the run (all sets)
        Sall = A @ X.T
        for r, k in enumerate(ia):
            Sall[r, k] = -np.inf
        nn_all = float((Sall.argmax(1) == np.array(ij)).mean())
        d = np.diag(S)
        off = S[~np.eye(len(ia), dtype=bool)]
        # best-F1 threshold over preprint x journal pairs
        best = (0.0, 0.0)
        for t in np.unique(np.round(np.concatenate([d, off]), 3)):
            tp = (d >= t).sum()
            fp = (off >= t).sum()
            fn = len(d) - tp
            f1 = 2 * tp / max(1, 2 * tp + fp + fn)
            if f1 > best[0]:
                best = (float(f1), float(t))
        hardest_non = np.sort(np.where(np.eye(len(ia), dtype=bool), -np.inf, S), axis=1)[:, -1]
        return {"pairs": len(ia), "top1_among_journal": round(top1, 3),
                "top1_among_all_texts": round(nn_all, 3),
                "top1_rewritten_only": round(float((S.argmax(1) == np.arange(len(ia)))[rewritten]
                                                   .mean()), 3) if rewritten.any() else None,
                "dup_cos_min_p10_median": [round(float(x), 3) for x in
                                           (d.min(), np.percentile(d, 10), np.median(d))],
                "closest_nondup_cos_median_p90_max": [
                    round(float(x), 3) for x in (np.median(hardest_non),
                                                 np.percentile(hardest_non, 90),
                                                 hardest_non.max())],
                "auc": round(auc(d, off), 4),
                "best_f1": round(best[0], 3), "at_threshold": best[1]}

    note("S2 spike: dup pairs text overlap", {
        "pairs": len(ia), "word_jaccard_median": round(float(np.median(jac)), 2),
        "rewritten_lt_0_6": int(rewritten.sum())})

    topic_idx = np.where(sets == "topic")[0]
    results = {}
    for f in sorted(data.glob("vec_*.npy")):
        name = f.stem[4:]
        V = np.load(f)
        if name == "s2api":
            ok = ~np.isnan(V).any(1)
            idx = np.array([k for k in topic_idx if ok[k]])
            r = {"covered_topic": int(len(idx))}
            if len(idx) >= 20:
                r["topic"] = topic_metrics(V, idx)
                # same subset with local SPECTER2, for a like-for-like comparison
                if (data / "vec_specter2.npy").exists():
                    L = np.load(data / "vec_specter2.npy")
                    r["topic_local_specter2_same_subset"] = topic_metrics(L, idx)
            if (data / "vec_specter2.npy").exists():
                L = np.load(data / "vec_specter2.npy")
                both = np.where(ok)[0]
                if len(both):
                    agree = (norm(V[both]) * norm(L[both])).sum(1)
                    r["cos_s2api_vs_local_specter2"] = {
                        "n": int(len(both)),
                        "median": round(float(np.median(agree)), 4),
                        "min": round(float(agree.min()), 4)}
            results[name] = r
        else:
            results[name] = {"topic": topic_metrics(V, topic_idx), "dup": dup_metrics(V)}
        note(f"S2 spike: quality {name}", results[name])

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a") as fh:
            fh.write("## S2 spike results\n\n```json\n" + json.dumps(results, indent=1) + "\n```\n")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["fetch", "embed", "s2vec", "score"])
    ap.add_argument("--data", type=Path, default=Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "s2")
    ap.add_argument("--model")
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args()
    if a.cmd == "fetch":
        fetch(a.data)
    elif a.cmd == "embed":
        embed(a.model, a.data, a.threads)
    elif a.cmd == "s2vec":
        s2vec(a.data)
    else:
        score(a.data)


if __name__ == "__main__":
    sys.exit(main())
