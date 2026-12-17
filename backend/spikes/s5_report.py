"""Spike S5 (#35): the markdown report from data/s5/tables.json (aggregates only: no titles,
abstracts or ids). Every number is labelled: (meas.) measured on the fetched data, (est.) estimated.
"""

from __future__ import annotations

from datetime import date


def f(x, nd: int = 2) -> str:
    if x is None:
        return "–"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def ci(lo, hi, nd: int = 2) -> str:
    return f"[{f(lo, nd)}, {f(hi, nd)}]" if lo is not None else "[–]"


def render(t: dict, s5: dict, cfg: dict, spend) -> str:
    L = [f"# S5 report (#35): when does a paper's importance become visible?", "",
         f"Generated {date.today().isoformat()}. Labels: (meas.) measured on this run's data; (est.) "
         "estimated (scaled or modelled). Aggregates only.", ""]
    an, sgc = s5["analysis"], s5["signals"]

    # ---- cohorts
    L += ["## Cohorts (meas.)", "", "| Cohort | Field | Population | Sampled | Junk-filter survivors |", "|---|---|---|---|---|"]
    for name, m in (t.get("meta") or {}).items():
        surv = ((t.get("survival") or {}).get(name) or {}).get("survived") or {}
        for g, n in sorted((m.get("population") or {}).items()):
            L.append(f"| {name} | {g} | {n} | {(m.get('sampled') or {}).get(g, 0)} | {surv.get(g, '–')} |")
    for name, s in (t.get("survival") or {}).items():
        L.append(f"\n{name} drops (meas.): {s.get('drops')}")
    for name, u in (t.get("undated_share") or {}).items():
        L.append(f"\n{name}: share of citations with no date, left out of as-of counts (meas.): {f(u, 3)}")
    L.append("")

    # ---- build-up
    bu = (t.get("buildup") or {}).get("C1") or []
    if bu:
        L += ["## 1. Signal build-up, C1 (outcome: top 10% of citations within field) (meas.)", "",
              f"Lift = share of the top {sgc['top_signal_share']:.0%} by signal that later mattered / base rate, "
              f"{an['ci']:.0%} bootstrap CI ({an['bootstrap']} resamples). Visible = lift >= {an['visible_lift']} "
              f"with lower bound >= {an['visible_lift_lower']}. Stable = Jaccard of the top set vs a week later "
              f">= {an['stable_jaccard']}.", ""]
        groups = sorted({r["group"] for r in bu})
        sigs = sorted({r["signal"] for r in bu}, key=lambda s: ["cites", "influential", "commentary", "reuse",
                                                                 "accepted", "any", "any_no_commentary", "any_no_accepted"].index(s))
        L += ["### Age at which each signal becomes visible (days; – = never by 150)", "",
              "| Field | " + " | ".join(sigs) + " |", "|---|" + "---|" * len(sigs)]
        for g in groups:
            row = []
            for s in sigs:
                ages = sorted(r["age"] for r in bu if r["group"] == g and r["signal"] == s and r["visible"])
                row.append(str(ages[0]) if ages else "–")
            L.append(f"| {g} | " + " | ".join(row) + " |")
        L.append("")
        for g in groups:
            L += [f"### {g}", "", "| Signal | Age | Fired / picked | Lift [CI] | AUC [CI] | Lift, post-age citations only | "
                  "Lift vs any outcome / without O2 | Jaccard next wk | tau next wk |",
                  "|---|---|---|---|---|---|---|---|---|"]
            for r in bu:
                if r["group"] != g or r["signal"] not in ("cites", "influential", "commentary", "reuse", "any",
                                                          "any_no_commentary", "any_no_accepted"):
                    continue
                L.append(f"| {r['signal']} | {r['age']} | {r['fired']}/{r['n']} / {r.get('picked', '–')} | {f(r['lift'])} {ci(r['lift_lo'], r['lift_hi'])} | "
                         f"{f(r['auc'])} {ci(r['auc_lo'], r['auc_hi'])} | {f(r['lift_post'])} | "
                         f"{f(r['lift_any'])} / {f(r['lift_any_no_o2'])} | {f(r['jaccard_next'])} | {f(r['tau_next'])} |")
            L.append("")
    # ---- growth
    gr = t.get("growth") or {}
    if gr:
        L += ["## Build-up rates, C1 (2025) vs C2 (2026) (meas.)", "",
              "| Field | Age | C1 >=1 cite | C2 >=1 cite | C1 >=3 | C2 >=3 | C1 commentary | C2 commentary |",
              "|---|---|---|---|---|---|---|---|"]
        c2 = {(r["group"], r["age"]): r for r in gr.get("C2", [])}
        for r in gr.get("C1", []):
            o = c2.get((r["group"], r["age"]), {})
            L.append(f"| {r['group']} | {r['age']} | {f(r['cites1'])} | {f(o.get('cites1'))} | {f(r['cites3'])} | "
                     f"{f(o.get('cites3'))} | {f(r['comm1'], 3)} | {f(o.get('comm1'), 3)} |")
        L += ["", "C2 ages past ~150 days aren't reached by the run date; its rows there are truncated counts.", ""]

    # ---- backtest
    ch = t.get("chosen") or {}
    if ch:
        L += ["## 2. Watch-list backtest (C1: chosen on week 1, reported on week 2)", "",
              "Picks/day are scaled to the field's full nightly volume (est.); lift, precision and recall are "
              "on the sample (meas.). Random baseline: lift 1 by definition, CI at the same pick count. "
              "Triage baseline: top picks by the day-0 triage composite at the same pick rate (titles and venues hidden in C1).", "",
              "| Field | Outcome | Commentary signal | Min picks/day | Window | Bar | Wk2 picks/day (est.) | Wk2 lift [CI] | "
              "Wk2 lift, post-window citations only | Wk2 recall | Median days to pick | Random CI | Triage lift |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for g, res in sorted(ch.items()):
            for label, e in res.items():
                o, wc = label.split("|")
                p, w2 = e.get("chosen_on_week1"), e.get("week2") or {}
                if not p:
                    L.append(f"| {g} | {o} | {wc} | {f(e['min_per_day'])} | – | no cell meets the volume | | | | | | | |")
                    continue
                L.append(f"| {g} | {o} | {wc} | {f(e['min_per_day'])} | {p['window']} | {p['bar']} | {f(w2.get('per_day'))} | "
                         f"{f(w2.get('lift'))} {ci(w2.get('lift_lo'), w2.get('lift_hi'))} | {f(w2.get('lift_post'))} | {f(w2.get('recall'))} | "
                         f"{f(w2.get('median_days'), 0)} | {ci(*(e.get('random_ci') or (None, None)))} | {f(e.get('triage_lift'))} |")
        L.append("")
        for g, cells in sorted((t.get("grid") or {}).items()):
            L += [f"Top grid cells, {g}, week 1, outcome O1 (meas.; per_day est.):", "",
                  "| Window | Bar | Picks | Picks/day | Lift | Lift, post-window citations only | Recall |",
                  "|---|---|---|---|---|---|---|"]
            for c in cells[:8]:
                L.append(f"| {c['window']} | {c['bar']} | {c['picks']} | {f(c['per_day'])} | {f(c['lift'])} | "
                         f"{f(c.get('lift_post'))} | {f(c['recall'])} |")
            L.append("")
    ov = t.get("o1_vs_openalex") or {}
    if ov:
        L += ["O1 vs OpenAlex `is_in_top_10_percent` (field-normalised by type, year, subfield) (meas.):", "",
              "| Field | n | O1 | OpenAlex top 10% | kappa |", "|---|---|---|---|---|"]
        for g, r in sorted(ov.items()):
            L.append(f"| {g} | {r['n']} | {r['o1']} | {r['oa_top10']} | {f(r['kappa'])} |")
        L.append("")

    # ---- judge
    jt = t.get("judge") or {}
    if jt.get("setups"):
        L += ["## 3. Day-0 judge vs experts (meas.)", "",
              "Targets `curated:<type>` are the same scores within one source type (arXiv / journal / "
              "preprint): if the overall AUC is high but these are near 0.5, the source line, not the paper, "
              "drove it. Recall@s: share of expert picks that would make a short-list of s on a night with the field's "
              "expected survivors (est. re-weighting). Fields under "
              f"{s5['judge']['min_positives']} positives are 'not measurable per field' (pooled result counts).", "",
              "| Field | Target | Setup | n (pos) | AUC [CI] | Median pct rank | Recall@10 / 20 / 40 | Measurable |",
              "|---|---|---|---|---|---|---|---|"]
        for k, r in sorted(jt["setups"].items()):
            if k.endswith("J3_curve"):
                continue
            g, target, setup = k.split("|")
            rc = r["recall"]
            L.append(f"| {g} | {target} | {setup} | {r['n']} ({r['positives']}) | {f(r['auc'])} {ci(r['auc_lo'], r['auc_hi'])} | "
                     f"{f(r['median_pct_rank'])} | {' / '.join(f(rc.get(s, rc.get(str(s)))) for s in s5['judge']['shortlist_sizes'])} | "
                     f"{'yes' if r['measurable'] else 'no'} |")
        L.append("")
        curves = {k: v for k, v in jt["setups"].items() if k.endswith("J3_curve")}
        if curves:
            L += ["J3: AUC by k (mean of k runs, subsampled) (meas.):", "", "| Field | Target | " +
                  " | ".join(f"k={k}" for k in range(1, s5["judge"]["k_max"] + 1)) + " |",
                  "|---|---|" + "---|" * s5["judge"]["k_max"]]
            for k, v in sorted(curves.items()):
                g, target, _ = k.split("|")
                L.append(f"| {g} | {target} | " + " | ".join(f(v.get(i, v.get(str(i)))) for i in range(1, s5["judge"]["k_max"] + 1)) + " |")
            L.append("")
        mix = jt.get("source_mix") or {}
        if mix:
            L += ["Source types in the judge set (meas.):", ""]
            for k, v in sorted(mix.items()):
                L.append(f"- {k}: positives {v['positives']}, negatives {v['negatives']}")
            L.append("")
        L.append(f"Pairwise position bias, share of 'A' answers (meas.): {f(jt.get('position_bias_A'))}")
        cpc = jt.get("cost_per_call") or {}
        if cpc:
            j = s5["judge"]
            short = 20 * len(j["set_size"])
            surv = sum(j["nightly_survivors"].values())
            nightly = {"J2, k=1 on a short-list of 20/field": cpc.get("J2", 0) * short,
                       f"J3, k={j['k_max']} on the short-list": (cpc.get("J2", 0) + (j["k_max"] - 1) * cpc.get("J3", cpc.get("J2", 0))) * short,
                       f"J4 pairwise, {j['pairs_per_paper']} opponents x 2 orders": cpc.get("J4", 0) * short * j["pairs_per_paper"],
                       "One score on every survivor": cpc.get("J2", 0) * surv}
            L += ["", "| Setup at nightly volume | $/night (est.) | $/month (est.) |", "|---|---|---|"]
            for k, v in nightly.items():
                L.append(f"| {k} | {v:.3f} | {v * 30:.2f} |")
            L.append(f"\nCost per call (meas.): " + ", ".join(f"{k} ${v:.5f}" for k, v in cpc.items()))
        L.append("")
        from .s5 import sonnet_allowed
        if sonnet_allowed(t):
            L.append("**Every Haiku setup's AUC CI includes 0.5: the plan allows one Sonnet re-run of the best setup "
                     f"(<= ${s5['judge']['sonnet_max_usd']}).**\n")

    pr = t.get("probe") or {}
    if pr:
        L += ["## Memorisation probe (meas.)", "", "| Cohort | n | Recalled | Rate | Contaminated (> "
              f"{s5['judge']['probe']['contaminated_above']:.0%}) |", "|---|---|---|---|---|"]
        for name, r in pr.items():
            L.append(f"| {name} | {r['n']} | {r['recalled']} | {f(r['rate'], 3)} | {'yes' if r['contaminated'] else 'no'} |")
        L.append("")

    L += ["## Caveats", "",
          "- Rebuilt citation counts use citing papers' dates; a nightly refresh sees them later (indexing lag, "
          "not visible here). The live watch list's first weeks measure the shift.",
          "- Reuse dates are Hugging Face repo creation dates, not when the paper link was added; Spaces are counts only.",
          f"- Commentary sources not rebuildable for past periods: {', '.join(sgc['commentary']['not_rebuildable'])}.",
          "- Journal acceptance uses the publication date as a stand-in, and overlaps outcome O3 (a top venue is "
          "an acceptance): read `any_no_accepted` for the signal without it.",
          "- The $30 monthly guard sees only this machine's development spend log, not other machines' runs.", "",
          "## Spend", "",
          f"S5 batches (meas.): ${spend.measured:.2f}; still running (est.): ${spend.pending:.2f}. "
          f"Hard stop ${s5['budget']['max_usd']:.2f}.", ""]
    return "\n".join(L)
