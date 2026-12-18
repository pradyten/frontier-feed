"""S5 (#35) statistics: lift, AUC, bootstrap, Kendall tau, Jaccard, bar choice, post-window outcome,
first crossing, Bradley-Terry, short-list recall."""

import math
import random

import pytest

from spikes import s5_stats as st


def test_lift_against_real_base_rate():
    pop = {f"p{i}" for i in range(100)}
    outcome = {f"p{i}" for i in range(10)}           # base rate 10%
    picked = {"p0", "p1", "p2", "p50"}               # 3/4 = 75% precision
    assert st.lift(picked, outcome, pop) == pytest.approx(7.5)
    assert st.lift(set(), outcome, pop) is None
    assert st.lift(picked, set(), pop) is None


def test_precision_recall():
    pop = {"a", "b", "c", "d"}
    p, r = st.precision_recall({"a", "b"}, {"a", "c"}, pop)
    assert (p, r) == (0.5, 0.5)


def test_auc_perfect_random_and_ties():
    sc = {"a": 3, "b": 2, "c": 1, "d": 0}
    assert st.auc(sc, {"a", "b"}) == 1.0
    assert st.auc(sc, {"c", "d"}) == 0.0
    assert st.auc({"a": 1, "b": 1, "c": 1}, {"a"}) == 0.5          # all tied
    assert st.auc(sc, set()) is None
    # matches the pairwise definition on a mixed case
    sc2 = {"a": 5, "b": 3, "c": 3, "d": 1, "e": 4}
    pos = {"b", "e"}
    pairs = [(sc2[p] > sc2[n]) + 0.5 * (sc2[p] == sc2[n]) for p in pos for n in sc2 if n not in pos]
    assert st.auc(sc2, pos) == pytest.approx(sum(pairs) / len(pairs))
    assert st._auc_lists([sc2[k] for k in pos], [sc2[k] for k in sc2 if k not in pos]) == pytest.approx(st.auc(sc2, pos))


def test_bootstrap_ci_contains_estimate_and_is_seeded():
    rnd = random.Random(1)
    sc = {f"k{i}": rnd.random() + (0.5 if i < 50 else 0) for i in range(200)}
    pos = {f"k{i}" for i in range(50)}
    lo, hi = st.auc_ci(sc, pos, n=300, seed=3)
    a = st.auc(sc, pos)
    assert lo < a < hi and 0.5 < lo
    assert st.auc_ci(sc, pos, n=300, seed=3) == (lo, hi)


def test_lift_ci_brackets_lift():
    pop = [f"p{i}" for i in range(500)]
    outcome = {f"p{i}" for i in range(50)}
    picked = {f"p{i}" for i in range(0, 50, 2)} | {f"p{i}" for i in range(100, 125)}
    lo, hi = st.lift_ci(picked, outcome, pop, n=400, seed=0)
    lf = st.lift(picked, outcome, set(pop))
    assert lo < lf < hi
    assert lo > 1.0


def test_generic_bootstrap_none_when_undefined():
    assert st.bootstrap_ci(["a", "b"], lambda s: None, n=50) == (None, None)


def test_kendall_tau_b():
    a = {"x": 1, "y": 2, "z": 3, "w": 4}
    assert st.kendall_tau_b(a, a) == pytest.approx(1.0)
    assert st.kendall_tau_b(a, {k: -v for k, v in a.items()}) == pytest.approx(-1.0)
    # with ties: tau-b formula by hand. a = 1,2,2,3; b = 1,3,2,3
    a2 = {"p": 1, "q": 2, "r": 2, "s": 3}
    b2 = {"p": 1, "q": 3, "r": 2, "s": 3}
    # pairs: pq c, pr c, ps c, qr ties_a, qs ties_b, rs c -> C=4, D=0, ta=1, tb=1
    assert st.kendall_tau_b(a2, b2) == pytest.approx(4 / math.sqrt(5 * 5))
    assert st.kendall_tau_b({"a": 1}, {"a": 1}) is None


def test_kendall_subset_is_seeded():
    a = {f"k{i}": i for i in range(50)}
    assert st.kendall_tau_b(a, a, max_n=10, seed=1) == pytest.approx(1.0)


def test_jaccard():
    assert st.jaccard({1, 2, 3}, {2, 3, 4}) == 0.5
    assert st.jaccard(set(), set()) is None


def test_top_share_breaks_ties_by_seed_not_key_order():
    sc = {f"k{i:03d}": 0.0 for i in range(100)}
    sc["k050"] = 5.0
    top = st.top_share(sc, 0.05, seed=1)
    assert len(top) == 5 and "k050" in top
    assert top != {"k000", "k001", "k002", "k003", "k050"} or st.top_share(sc, 0.05, seed=2) != top
    assert st.top_share(sc, 0.05, seed=1) == top


def test_outcome_top_includes_ties_and_never_zero():
    vals = {f"p{i}": v for i, v in enumerate([0, 0, 0, 1, 1, 2, 3, 5, 9, 9])}
    assert st.outcome_top(vals, 0.10) == {"p8", "p9"}                 # tie at the top: both in
    assert st.outcome_top({"a": 0, "b": 0}, 0.5) == set()


def test_percentile_ranks_average_ties():
    pr = st.percentile_ranks({"a": 1, "b": 2, "c": 2, "d": 3})
    assert pr["a"] == 0.0 and pr["d"] == 1.0 and pr["b"] == pr["c"] == pytest.approx(0.5)


def test_count_first_crossing_and_post_window_only():
    ages = [3, 10, 10, 40, 200]
    assert st.count_at(ages, 10) == 3
    assert st.first_crossing(ages, 1) == 3
    assert st.first_crossing(ages, 3) == 10
    assert st.first_crossing(ages, 6) is None
    assert st.first_crossing(ages, 0) == 0
    # post-window-only outcome counts only citations after the window, none the signal already saw
    assert st.count_after(ages, 10) == 2
    assert st.count_after(ages, 10) + st.count_at(ages, 10) == len(ages)


def test_choose_cell_volume_then_lift_then_recall_then_window():
    cells = [
        {"window": 28, "lift": 9.0, "per_day": 1.0, "recall": 0.1},     # too few picks
        {"window": 56, "lift": 4.0, "per_day": 7.0, "recall": 0.3},
        {"window": 28, "lift": 4.0, "per_day": 6.0, "recall": 0.3},     # same lift and recall, shorter window
        {"window": 14, "lift": 3.0, "per_day": 9.0, "recall": 0.6},
        {"window": 14, "lift": None, "per_day": 50.0, "recall": None},
    ]
    best = st.choose_cell(cells, min_per_day=5.66)
    assert best["window"] == 28 and best["lift"] == 4.0
    assert st.choose_cell(cells, min_per_day=100) is None


def test_visible_rule():
    assert st.visible(3.2, 2.1, 3, 2)
    assert not st.visible(3.2, 1.9, 3, 2)
    assert not st.visible(None, None, 3, 2)


def test_bradley_terry_orders_players_and_handles_unbeaten():
    comps = [("a", "b")] * 8 + [("b", "a")] * 2 + [("b", "c")] * 8 + [("c", "b")] * 2 + [("a", "c")] * 5
    s = st.bradley_terry(comps)
    assert s["a"] > s["b"] > s["c"]
    assert all(math.isfinite(v) for v in s.values())      # "a" never loses to c: prior keeps it finite
    assert st.bradley_terry([]) == {}


def test_median_and_median_percentile_rank():
    assert st.median([3, 1, 2]) == 2
    assert st.median([1, 2, 3, 4]) == 2.5
    assert st.median([]) is None
    sc = {"a": 10, "b": 9, "c": 1, "d": 0}
    assert st.median_percentile_rank(sc, {"a", "b"}) == pytest.approx((1.0 + 2 / 3) / 2)


def test_shortlist_recall_reweights_to_night_size():
    sc = {f"n{i}": i for i in range(100)}               # negatives 0..99
    sc.update({"p_top": 1000, "p_mid": 49.5})
    pos = {"p_top", "p_mid"}
    # night of 1000 survivors: p_top beats every negative (rank 1); p_mid beats half (rank ~500)
    assert st.shortlist_recall(sc, pos, 20, 1000) == 0.5
    assert st.shortlist_recall(sc, pos, 600, 1000) == 1.0
    assert st.shortlist_recall({"p": 1}, {"p"}, 10, 100) is None


def test_kappa():
    pop = {1, 2, 3, 4}
    assert st.kappa({1, 2}, {1, 2}, pop) == pytest.approx(1.0)
    assert st.kappa({1, 2}, {3, 4}, pop) == pytest.approx(-1.0)
