"""Spike S5 (#35): signal build-up and the watch-list backtest (plan §1 "Measurement", §2).

Input is a paper table: one dict per junk-filter survivor of a cohort,
  {"key", "group", "week", "ev": {signal: [ages in days since v1]}, "total_cites",
   "oa_top10", "o2", "o3", "triage"}
built by s5.py from the fetched signals. Everything here is pure computation.

Outcomes ("later mattered", at the latest date):
  O1  top 10% of citations within field x cohort (field-normalised by construction);
      O1_post(t): the same on citations received after age t only (no overlap with the signal)
  O2  expert commentary at any time            O3  a top venue from the fixed per-field list
  any = O1 | O2 | O3;   any_no_o2 = O1 | O3   (circularity control: commentary is also a signal)
"""

from __future__ import annotations

import random
from collections import defaultdict

from . import s5_stats as st

SIGNALS = ["cites", "influential", "commentary", "reuse", "accepted"]
# "any" signal variants and the signals each leaves out. any_no_commentary: commentary is also
# outcome O2; any_no_accepted: journal acceptance overlaps outcome O3 (a top venue is an acceptance).
ANY_VARIANTS = {"any": (), "any_no_commentary": ("commentary",), "any_no_accepted": ("accepted",)}


def by_group(papers: list[dict]) -> dict[str, list[dict]]:
    out = defaultdict(list)
    for p in papers:
        out[p["group"]].append(p)
    return dict(out)


def outcomes(ps: list[dict], share: float, post_after: int | None = None) -> dict[str, set[str]]:
    o1 = st.outcome_top({p["key"]: p["total_cites"] for p in ps}, share)
    o2 = {p["key"] for p in ps if p.get("o2")}
    o3 = {p["key"] for p in ps if p.get("o3")}
    out = {"O1": o1, "O2": o2, "O3": o3, "any": o1 | o2 | o3, "any_no_o2": o1 | o3}
    if post_after is not None:
        out["O1_post"] = st.outcome_top({p["key"]: st.count_after(p["ev"]["cites"], post_after) for p in ps}, share)
    return out


def signal_scores(ps: list[dict], sig: str, t: int) -> dict[str, float]:
    if sig in ANY_VARIANTS:
        sigs = [s for s in SIGNALS if s not in ANY_VARIANTS[sig]]
        per = [st.percentile_ranks({p["key"]: st.count_at(p["ev"][s], t) for p in ps}) for s in sigs]
        # max percentile among signals that have fired; papers with nothing get 0
        return {p["key"]: max([pr[p["key"]] for pr, s in zip(per, sigs) if st.count_at(p["ev"][s], t) > 0],
                              default=0.0) for p in ps}
    return {p["key"]: float(st.count_at(p["ev"][sig], t)) for p in ps}


def fired_top(sc: dict[str, float], share: float, seed: int) -> set[str]:
    """The top `share` by signal, among papers where the signal has fired: a tied block of zeros
    is no selection, so a signal that rarely fires picks fewer papers (and none when it never has)."""
    return {k for k in st.top_share(sc, share, seed) if sc[k] > 0}


def buildup(papers: list[dict], s5: dict, seed: int = 0) -> list[dict]:
    """Per field x signal x age: AUC and lift (top 5% by signal) against O1, with CIs, plus lift on
    the post-age-only outcome and whether the signal is "visible"; stability vs age t + 7."""
    sg, an = s5["signals"], s5["analysis"]
    rows = []
    for g, ps in sorted(by_group(papers).items()):
        keys = sorted(p["key"] for p in ps)
        o = outcomes(ps, sg["outcome_top_share"])
        for sig in SIGNALS + list(ANY_VARIANTS):
            for t in sg["ages"]:
                sc = signal_scores(ps, sig, t)
                top = fired_top(sc, sg["top_signal_share"], seed)
                post = outcomes(ps, sg["outcome_top_share"], post_after=t)["O1_post"]
                lf = st.lift(top, o["O1"], set(keys))
                lo, hi = st.lift_ci(top, o["O1"], keys, n=an["bootstrap"], ci=an["ci"], seed=seed)
                au = st.auc(sc, o["O1"])
                alo, ahi = st.auc_ci(sc, o["O1"], n=an["bootstrap"], ci=an["ci"], seed=seed)
                nxt = signal_scores(ps, sig, t + 7)
                jac = st.jaccard(top, fired_top(nxt, sg["top_signal_share"], seed))
                rows.append({
                    "group": g, "signal": sig, "age": t, "n": len(ps), "n_outcome": len(o["O1"]),
                    "fired": sum(1 for v in sc.values() if v > 0), "picked": len(top),
                    "lift": lf, "lift_lo": lo, "lift_hi": hi, "auc": au, "auc_lo": alo, "auc_hi": ahi,
                    "lift_post": st.lift(top, post, set(keys)),
                    "lift_any": st.lift(top, o["any"], set(keys)),
                    "lift_any_no_o2": st.lift(top, o["any_no_o2"], set(keys)),
                    "visible": st.visible(lf, lo, an["visible_lift"], an["visible_lift_lower"]),
                    "tau_next": st.kendall_tau_b(sc, nxt, an.get("tau_max_n"), seed), "jaccard_next": jac,
                    "stable": jac is not None and jac >= an["stable_jaccard"],
                })
    return rows


def visible_age(rows: list[dict], group: str, signal: str) -> int | None:
    ages = sorted(r["age"] for r in rows if r["group"] == group and r["signal"] == signal and r["visible"])
    return ages[0] if ages else None


def growth(papers: list[dict], ages: list[int]) -> list[dict]:
    """Build-up rates: share of papers with >= 1 and >= 3 citations, and with any commentary or reuse,
    by age (C1 vs C2 comparison; C2's outcomes are immature, so only rates)."""
    rows = []
    for g, ps in sorted(by_group(papers).items()):
        for t in ages:
            n = len(ps)
            rows.append({"group": g, "age": t, "n": n,
                         "cites1": sum(st.count_at(p["ev"]["cites"], t) >= 1 for p in ps) / n,
                         "cites3": sum(st.count_at(p["ev"]["cites"], t) >= 3 for p in ps) / n,
                         "infl1": sum(st.count_at(p["ev"]["influential"], t) >= 1 for p in ps) / n,
                         "comm1": sum(st.count_at(p["ev"]["commentary"], t) >= 1 for p in ps) / n,
                         "reuse1": sum(st.count_at(p["ev"]["reuse"], t) >= 1 for p in ps) / n})
    return rows


# ---- the grid ------------------------------------------------------------------------------------
def bars(s5: dict, include_commentary: bool = True) -> list[dict]:
    """Single-signal bars, and "any one met" bars (watchlist.proven): cited_gain x influential x
    reuse, with commentary >= 1 when included."""
    b = s5["backtest"]["bars"]
    out = [{k: v} for k in ("cited_gain", "influential", "reuse") for v in b[k]]
    if include_commentary:
        out += [{"commentary": v} for v in b["commentary"]]
    for c in b["cited_gain"]:
        for i in b["influential"]:
            for r in b["reuse"]:
                bar = {"cited_gain": c, "influential": i, "reuse": r}
                if include_commentary:
                    bar["commentary"] = b["commentary"][0]
                out.append(bar)
    return out


BAR_SIGNAL = {"cited_gain": "cites", "influential": "influential", "commentary": "commentary", "reuse": "reuse"}


def pick_day(p: dict, bar: dict, window: int) -> int | None:
    """The first age <= window at which any one of the bar's thresholds is met. cited_gain counts
    citations after the paper entered the list (day 0: anything dated <= 0 is the baseline)."""
    days = []
    for name, thr in bar.items():
        ages = p["ev"][BAR_SIGNAL[name]]
        if name == "cited_gain":
            ages = [a for a in ages if a > 0]
        d = st.first_crossing(ages, int(thr))
        if d is not None and d <= window:
            days.append(max(d, 0))
    return min(days) if days else None


def bar_name(bar: dict) -> str:
    return " or ".join(f"{k}>={v}" for k, v in bar.items())


def grid(ps: list[dict], s5: dict, scale: float, days: int, outcome: set[str],
         include_commentary: bool = True, seed: int = 0) -> list[dict]:
    """Every window x bar for one field's papers. per_day is scaled to the field's real nightly
    volume (scale = estimated survivors in the population / survivors in the sample; estimated)."""
    keys = {p["key"] for p in ps}
    cells = []
    for w in s5["backtest"]["windows"]:
        post = outcomes(ps, s5["signals"]["outcome_top_share"], post_after=w)["O1_post"]
        for bar in bars(s5, include_commentary):
            picked, when = set(), []
            for p in ps:
                d = pick_day(p, bar, w)
                if d is not None:
                    picked.add(p["key"])
                    when.append(d)
            cells.append(_cell(picked, when, outcome, keys, scale, days, w, bar_name(bar), bar, post))
        for x in s5["backtest"]["field_relative_top"]:
            sc = {p["key"]: float(st.count_at(p["ev"]["cites"], w)) for p in ps}
            picked = {k for k in st.top_share(sc, x, seed) if sc[k] > 0}
            cells.append(_cell(picked, [w] * len(picked), outcome, keys, scale, days, w,
                               f"top {x:.0%} of field by citations at day {w}", {"field_relative": x}, post))
    return cells


def _cell(picked, when, outcome, keys, scale, days, w, name, bar, post=None):
    """`post`: O1 on citations received after the window only (no overlap with what the bar saw)."""
    prec, rec = st.precision_recall(picked, outcome, keys)
    return {"window": w, "bar": name, "bar_spec": bar, "picks": len(picked),
            "per_day": len(picked) * scale / days, "precision": prec, "recall": rec,
            "lift": st.lift(picked, outcome, keys), "median_days": st.median(when),
            "lift_post": st.lift(picked, post, keys) if post is not None else None}


def evaluate_cell(ps: list[dict], cell: dict, s5: dict, scale: float, days: int, outcome: set[str], seed: int = 0) -> dict:
    """Re-score one chosen cell on other papers (C1 week 2), with a lift CI."""
    keys = sorted(p["key"] for p in ps)
    bar, w = cell["bar_spec"], cell["window"]
    if "field_relative" in bar:
        sc = {p["key"]: float(st.count_at(p["ev"]["cites"], w)) for p in ps}
        picked = {k for k in st.top_share(sc, bar["field_relative"], seed) if sc[k] > 0}
        when = [w] * len(picked)
    else:
        picked, when = set(), []
        for p in ps:
            d = pick_day(p, bar, w)
            if d is not None:
                picked.add(p["key"])
                when.append(d)
    post = outcomes(ps, s5["signals"]["outcome_top_share"], post_after=w)["O1_post"]
    out = _cell(picked, when, outcome, set(keys), scale, days, w, cell["bar"], bar, post)
    an = s5["analysis"]
    out["lift_lo"], out["lift_hi"] = st.lift_ci(picked, outcome, keys, n=an["bootstrap"], ci=an["ci"], seed=seed)
    return out


def random_baseline(keys: list[str], outcome: set[str], n_pick: int, reps: int = 1000, ci: float = 0.9, seed: int = 0):
    """Lift of random picks of the same size: 1 by definition; the CI shows the noise at that size."""
    rnd = random.Random(seed)
    vals = []
    pop = set(keys)
    for _ in range(reps):
        if n_pick <= 0 or n_pick > len(keys):
            break
        v = st.lift(set(rnd.sample(keys, n_pick)), outcome, pop)
        if v is not None:
            vals.append(v)
    if not vals:
        return None, None
    vals.sort()
    return vals[int((1 - ci) / 2 * (len(vals) - 1))], vals[int((1 + ci) / 2 * (len(vals) - 1))]


def triage_baseline(ps: list[dict], outcome: set[str], n_pick: int, seed: int = 0) -> float | None:
    """Day-0 triage alone at the same pick rate as the bar's n_pick among ps."""
    sc = {p["key"]: p["triage"] for p in ps if p.get("triage") is not None}
    if not sc or n_pick <= 0:
        return None
    # same pick *rate* as the bar: triage covers a subset of the papers, so it picks
    # n_pick / len(ps) of the papers it scored
    top = st.top_share(sc, n_pick / len(ps), seed)
    return st.lift(top, outcome, set(sc))


def min_per_day(group: str, cfg: dict, s5: dict) -> float:
    b = s5["backtest"]
    return b["volume_ratio"] * cfg["fields"]["active"][group]["share"] * b["daily_cards"]
