"""Spike S5 (#35): the statistics, with no I/O (unit-tested in tests/test_s5_stats.py).

Lift, AUC, bootstrap CIs, Kendall tau-b, Jaccard, top-share selection, field percentiles,
first-crossing ages of count signals, the bar-selection rule, Bradley-Terry and short-list
recall re-weighted to a real night. Standard library only.
"""

from __future__ import annotations

import math
import random
from collections import defaultdict


# ---- selection ----------------------------------------------------------------------------------
def top_share(scores: dict[str, float], share: float, seed: int = 0) -> set[str]:
    """The top `share` of keys by score: ceil(share * n) keys, ties broken by a seeded shuffle
    (so a block of tied zeros is sampled at random, not by key order)."""
    if not scores:
        return set()
    k = max(1, math.ceil(share * len(scores)))
    keys = sorted(scores)
    random.Random(seed).shuffle(keys)
    keys.sort(key=lambda x: -scores[x])         # stable: shuffle order breaks ties
    return set(keys[:k])


def outcome_top(values: dict[str, float], share: float) -> set[str]:
    """"Mattered": papers at or above the nearest-rank (1 - share) quantile, and above zero.
    Ties at the threshold are all in, so the outcome's real base rate can exceed `share`; lift is
    always computed against the real base rate."""
    vals = sorted(values.values(), reverse=True)
    if not vals:
        return set()
    k = max(1, math.ceil(share * len(vals)))
    q = vals[k - 1]                     # the k-th highest value
    return {key for key, v in values.items() if v >= q and v > 0}


def percentile_ranks(values: dict[str, float]) -> dict[str, float]:
    """Within-group percentile rank in [0, 1], ties averaged."""
    items = sorted(values.items(), key=lambda kv: kv[1])
    n = len(items)
    out, i = {}, 0
    while i < n:
        j = i
        while j + 1 < n and items[j + 1][1] == items[i][1]:
            j += 1
        r = ((i + j) / 2) / (n - 1) if n > 1 else 0.5
        for t in range(i, j + 1):
            out[items[t][0]] = r
        i = j + 1
    return out


# ---- enrichment -----------------------------------------------------------------------------------
def lift(picked: set[str], outcome: set[str], population: set[str]) -> float | None:
    """Precision of the picks divided by the outcome's base rate in the population."""
    picked = picked & population
    if not picked or not population:
        return None
    base = len(outcome & population) / len(population)
    if base == 0:
        return None
    return (len(picked & outcome) / len(picked)) / base


def precision_recall(picked: set[str], outcome: set[str], population: set[str]) -> tuple[float | None, float | None]:
    picked, out = picked & population, outcome & population
    p = len(picked & out) / len(picked) if picked else None
    r = len(picked & out) / len(out) if out else None
    return p, r


def auc(scores: dict[str, float], positives: set[str]) -> float | None:
    """Area under the ROC curve (Mann-Whitney U / (n_pos * n_neg)), ties count half."""
    pos = [scores[k] for k in scores if k in positives]
    neg = [scores[k] for k in scores if k not in positives]
    if not pos or not neg:
        return None
    ranks = percentile_ranks(scores)          # average ranks, rescaled
    n = len(scores)
    r = {k: v * (n - 1) + 1 for k, v in ranks.items()} if n > 1 else {k: 1.0 for k in scores}
    rsum = sum(r[k] for k in scores if k in positives)
    u = rsum - len(pos) * (len(pos) + 1) / 2
    return u / (len(pos) * len(neg))


def bootstrap_ci(keys: list[str], stat, n: int = 1000, ci: float = 0.90, seed: int = 0) -> tuple[float | None, float | None]:
    """Percentile bootstrap: resample keys with replacement, recompute stat(sample) (a list of
    keys, duplicates allowed). Resamples where stat is None are skipped."""
    rnd = random.Random(seed)
    vals = []
    for _ in range(n):
        s = [keys[rnd.randrange(len(keys))] for _ in keys]
        v = stat(s)
        if v is not None:
            vals.append(v)
    if len(vals) < max(10, n // 10):
        return None, None
    vals.sort()
    lo = vals[int(((1 - ci) / 2) * (len(vals) - 1))]
    hi = vals[int((1 - (1 - ci) / 2) * (len(vals) - 1))]
    return lo, hi


def lift_ci(picked: set[str], outcome: set[str], population: list[str], n: int = 1000, ci: float = 0.90,
            seed: int = 0):
    """Bootstrap CI of lift (resample the population with replacement). Lift depends only on the
    counts in the four picked x outcome cells, so each resample draws those counts directly."""
    cells = [0, 0, 0, 0]                     # picked&out, picked&!out, !picked&out, neither
    for k in population:
        cells[(0 if k in picked else 2) + (0 if k in outcome else 1)] += 1
    rnd = random.Random(seed)
    vals = []
    for _ in range(n):
        c = [0, 0, 0, 0]
        for i in rnd.choices(range(4), weights=cells, k=len(population)):
            c[i] += 1
        n_pick, n_out = c[0] + c[1], c[0] + c[2]
        if n_pick and n_out:
            vals.append((c[0] / n_pick) / (n_out / len(population)))
    return _percentiles(vals, n, ci)


def auc_ci(scores: dict[str, float], positives: set[str], n: int = 1000, ci: float = 0.90, seed: int = 0):
    """Stratified bootstrap CI of AUC: positives and negatives resampled separately (their counts
    fixed), drawing from each class's score histogram."""
    pos = [scores[k] for k in scores if k in positives]
    neg = [scores[k] for k in scores if k not in positives]
    if not pos or not neg:
        return None, None
    rnd = random.Random(seed)
    vals = [_auc_lists(rnd.choices(pos, k=len(pos)), rnd.choices(neg, k=len(neg))) for _ in range(n)]
    return _percentiles(vals, n, ci)


def _percentiles(vals: list[float], n: int, ci: float):
    if len(vals) < max(10, n // 10):
        return None, None
    vals.sort()
    return vals[int(((1 - ci) / 2) * (len(vals) - 1))], vals[int((1 - (1 - ci) / 2) * (len(vals) - 1))]


def _auc_lists(pos: list[float], neg: list[float]) -> float:
    import bisect
    neg_sorted = sorted(neg)
    total = 0.0
    for x in pos:
        lo = bisect.bisect_left(neg_sorted, x)
        hi = bisect.bisect_right(neg_sorted, x)
        total += lo + 0.5 * (hi - lo)
    return total / (len(pos) * len(neg))


# ---- stability -----------------------------------------------------------------------------------
def kendall_tau_b(a: dict[str, float], b: dict[str, float], max_n: int | None = None, seed: int = 0) -> float | None:
    """Kendall tau-b between two scorings of the same keys. O(n^2), so with max_n a seeded random
    subset of that many keys is used (an estimate of the same quantity)."""
    keys = sorted(set(a) & set(b))
    if max_n and len(keys) > max_n:
        keys = sorted(random.Random(seed).sample(keys, max_n))
    n = len(keys)
    if n < 2:
        return None
    conc = disc = ties_a = ties_b = 0
    xa = [a[k] for k in keys]
    xb = [b[k] for k in keys]
    for i in range(n):
        for j in range(i + 1, n):
            da = xa[i] - xa[j]
            db = xb[i] - xb[j]
            if da == 0 and db == 0:
                continue
            if da == 0:
                ties_a += 1
            elif db == 0:
                ties_b += 1
            elif (da > 0) == (db > 0):
                conc += 1
            else:
                disc += 1
    denom = math.sqrt((conc + disc + ties_a) * (conc + disc + ties_b))
    return (conc - disc) / denom if denom else None


def jaccard(a: set, b: set) -> float | None:
    if not a and not b:
        return None
    return len(a & b) / len(a | b)


# ---- signals over time ------------------------------------------------------------------------------
def count_at(event_ages: list[int], age: int) -> int:
    """Events (ages in days since v1) that happened by `age`."""
    return sum(1 for e in event_ages if e <= age)


def first_crossing(event_ages: list[int], threshold: int) -> int | None:
    """The age at which the count first reaches `threshold`, or None."""
    if threshold <= 0:
        return 0
    s = sorted(event_ages)
    return s[threshold - 1] if len(s) >= threshold else None


def count_after(event_ages: list[int], after: int) -> int:
    """Events strictly after `after` days: the post-window-only outcome (no overlap with the
    citations the signal itself counted)."""
    return sum(1 for e in event_ages if e > after)


# ---- the bar choice ------------------------------------------------------------------------------
def choose_cell(cells: list[dict], min_per_day: float) -> dict | None:
    """Highest lift among cells with picks/day >= min_per_day; ties by recall, then the shorter
    window. Cells are {"lift", "per_day", "recall", "window", ...}; lift None never wins."""
    ok = [c for c in cells if c.get("lift") is not None and (c.get("per_day") or 0) >= min_per_day]
    if not ok:
        return None
    return sorted(ok, key=lambda c: (-c["lift"], -(c.get("recall") or 0), c["window"]))[0]


def visible(lift_value: float | None, lift_lower: float | None, min_lift: float, min_lower: float) -> bool:
    return lift_value is not None and lift_lower is not None and lift_value >= min_lift and lift_lower >= min_lower


# ---- Bradley-Terry --------------------------------------------------------------------------------
def bradley_terry(comparisons: list[tuple[str, str]], iters: int = 200, prior: float = 1.0) -> dict[str, float]:
    """Log-strengths from (winner, loser) pairs by the MM algorithm (Hunter 2004). `prior` adds
    that many virtual wins and losses against a fixed average player, so papers that never win (or
    never lose) still get finite scores."""
    players = sorted({p for c in comparisons for p in c})
    if not players:
        return {}
    wins = defaultdict(float)
    n = defaultdict(float)
    for w, l in comparisons:
        wins[w] += 1
        n[(w, l)] += 1
        n[(l, w)] += 1
    opp = defaultdict(list)
    for (i, j), c in n.items():
        opp[i].append((j, c))
    p = {k: 1.0 for k in players}
    for _ in range(iters):
        new = {}
        for i in players:
            denom = sum(c / (p[i] + p[j]) for j, c in opp[i]) + 2 * prior / (p[i] + 1.0)
            new[i] = (wins[i] + prior) / denom
        # normalise to geometric mean 1 (the virtual player's strength)
        g = math.exp(sum(math.log(v) for v in new.values()) / len(new))
        delta = max(abs(new[k] / g - p[k]) for k in players)
        p = {k: v / g for k, v in new.items()}
        if delta < 1e-9:
            break
    return {k: math.log(v) for k, v in p.items()}


# ---- judge metrics -------------------------------------------------------------------------------
def median(xs: list[float]) -> float | None:
    s = sorted(xs)
    if not s:
        return None
    m = len(s) // 2
    return s[m] if len(s) % 2 else (s[m - 1] + s[m]) / 2


def median_percentile_rank(scores: dict[str, float], positives: set[str]) -> float | None:
    """Median percentile rank of positives among all scored papers (1.0 = top)."""
    pr = percentile_ranks(scores)
    return median([pr[k] for k in scores if k in positives])


def shortlist_recall(scores: dict[str, float], positives: set[str], s: int, night_n: int) -> float | None:
    """Share of positives that would make a short-list of `s` on a night of `night_n` survivors.
    A positive's expected rank on such a night is 1 + (night_n - 1) * P(a negative outscores it),
    with P estimated from the scored negatives (random survivors; ties count half)."""
    neg = sorted(scores[k] for k in scores if k not in positives)
    pos = [scores[k] for k in scores if k in positives]
    if not neg or not pos:
        return None
    import bisect
    hits = 0
    for x in pos:
        above = len(neg) - bisect.bisect_right(neg, x)
        tied = bisect.bisect_right(neg, x) - bisect.bisect_left(neg, x)
        p = (above + 0.5 * tied) / len(neg)
        if 1 + (night_n - 1) * p <= s:
            hits += 1
    return hits / len(pos)


def kappa(a: set, b: set, population: set) -> float | None:
    """Cohen's kappa between two binary labellings of the population."""
    n = len(population)
    if not n:
        return None
    a, b = a & population, b & population
    po = (len(a & b) + n - len(a | b)) / n
    pa, pb = len(a) / n, len(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return (po - pe) / (1 - pe) if pe < 1 else None
