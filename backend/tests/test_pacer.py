"""Budget pacer (#56): monthly pacing, fixed costs first, per-night ceiling, demand x margin."""

from datetime import date

import pytest

from frontier_feed import config, pacer

CFG = config.load()


def cfg(**budget):
    # the claims check's cold-start estimate off, so the arithmetic below is in round numbers
    c = {**CFG, "budget": {**CFG["budget"], **budget}, "cards": {**CFG["cards"]},
         "claims": {**CFG["claims"], "enabled": False}}
    return c


C = cfg(monthly_cap_usd=30.0, night_ceiling=3, cost_per_kept_card_usd=0.1, fixed_per_night_usd=0.0)


def test_nights_left_counts_tonight():
    assert pacer.nights_left(date(2026, 12, 1)) == 31
    assert pacer.nights_left(date(2026, 12, 31)) == 1
    assert pacer.nights_left(date(2027, 2, 28)) == 1


def test_cold_start_writes_what_the_even_share_allows():
    # December 1st, nothing spent: $30 / 31 nights = $0.968 even share -> 9 cards at $0.10. With no
    # usage there's no demand to justify the ceiling, so cold start stays at the even share.
    p = pacer.plan_night(date(2026, 12, 1), 0.0, C)
    assert p.demand is None and not p.cap_limited
    assert p.even_share_usd == pytest.approx(30 / 31)
    assert p.allowance_usd == pytest.approx(3 * 30 / 31) and p.affordable == 29
    assert p.cards == 9


def test_demand_rule_spends_only_what_is_needed():
    p = pacer.plan_night(date(2026, 12, 1), 0.0, C, reached=4)        # 4 x 1.5 = 6 wanted
    assert p.demand == 6 and p.cards == 6 and not p.cap_limited


def test_carry_over_light_days_raise_later_nights():
    """Budget a light night doesn't use stays in the pool: mid-month with little spent, the even
    share is bigger than at the start."""
    start = pacer.plan_night(date(2026, 12, 1), 0.0, C)
    light = pacer.plan_night(date(2026, 12, 16), 2.0, C)              # 15 light nights, $2 spent
    assert light.even_share_usd > start.even_share_usd
    assert light.even_share_usd == pytest.approx(28 / 16)


def test_ceiling_limits_one_binge_and_flags_the_cap():
    p = pacer.plan_night(date(2026, 12, 1), 0.0, C, reached=100)      # wants 150 cards
    assert p.cards == p.affordable == 29                               # 3 x $0.968 / $0.10
    assert p.cap_limited and p.limited_by == "ceiling"


def test_cap_never_exceeded_on_the_last_night():
    p = pacer.plan_night(date(2026, 12, 31), 29.5, C, reached=100)
    assert p.allowance_usd == pytest.approx(0.5) and p.cards == 5
    assert p.limited_by == "month"
    spent_over = pacer.plan_night(date(2026, 12, 20), 31.0, C, reached=3)
    assert spent_over.allowance_usd == 0 and spent_over.cards == 0 and spent_over.cap_limited


def test_fixed_costs_come_first():
    c = cfg(monthly_cap_usd=30.0, night_ceiling=3, cost_per_kept_card_usd=0.1, fixed_per_night_usd=0.5)
    p = pacer.plan_night(date(2026, 12, 22), 20.0, c, tonight_fixed_usd=0.3)
    # $10 left, 10 nights: 9 later nights x $0.5 reserved, tonight's $0.3 too -> $5.2 for cards
    assert p.reserve_usd == pytest.approx(4.5)
    assert p.even_share_usd == pytest.approx(5.2 / 10)
    # the reserve never goes negative or above what's left
    q = pacer.plan_night(date(2026, 12, 2), 29.0, c)
    assert q.reserve_usd == pytest.approx(1.0) and q.cards == 0


def test_running_cost_per_card_overrides_config():
    p = pacer.plan_night(date(2026, 12, 1), 0.0, C, cost_per_card_usd=0.2)
    assert p.cards == 4 and p.affordable == 14 and p.cost_per_card_usd == 0.2
    with pytest.raises(ValueError):
        pacer.plan_night(date(2026, 12, 1), 0.0, C, cost_per_card_usd=0)


def test_reached_per_day_and_demand():
    assert pacer.reached_per_day([], 7) is None                        # cold start
    assert pacer.reached_per_day([1, 2, 3, 4, 10, 10, 10, 10, 10, 10], 7) == pytest.approx(64 / 7)
    assert pacer.demand(None, 1.5) is None
    assert pacer.demand(5, 1.5) == 8                                    # rounded up
    assert pacer.demand(0, 1.5) == 0


def test_fixed_per_night_from_the_ledger():
    led = {"spend_items": {"a": {"usd": 0.1, "kind": "triage", "day": "2026-12-01"},
                           "b": {"usd": 0.2, "kind": "triage", "day": "2026-12-02"},
                           "c": {"usd": 3.0, "kind": "adjustment", "day": "2026-12-02"}}}
    assert pacer.fixed_per_night(led, C) == 0.0                         # < 3 nights: config value
    led["spend_items"]["d"] = {"usd": 0.3, "kind": "triage", "day": "2026-12-03"}
    assert pacer.fixed_per_night(led, C) == pytest.approx(0.2)


def test_shipped_config_gives_the_plan_estimate():
    """With the shipped config, a cold-start December night writes about what plan section 7
    estimates with #38's check on Sonnet (~6.4-7.8 cards a day at ~$0.108 a card)."""
    cpc = pacer.cold_start_cost_per_card(CFG)
    assert cpc == pytest.approx(0.071 + 0.037)
    p = pacer.plan_night(date(2026, 12, 1), 0.0, CFG, reached=4)        # 6 wanted
    assert p.cards == 6 and not p.cap_limited
    cold = pacer.plan_night(date(2026, 12, 1), 0.0, CFG)
    assert 6 <= cold.cards <= 7


def test_cold_start_cost_adds_the_claims_checks_estimate_for_its_model():
    """#38: the claims check is a per-card cost. Until the month measures its running cost per kept
    card (which includes the check, booked as card spend), the pacer adds the check's estimate."""
    base = CFG["budget"]["cost_per_kept_card_usd"]
    haiku = {**CFG, "claims": {**CFG["claims"], "model": "claude-haiku-5-5"}}
    assert pacer.cold_start_cost_per_card(haiku) == pytest.approx(base + 0.002)
    off = {**CFG, "claims": {**CFG["claims"], "enabled": False}}
    assert pacer.cold_start_cost_per_card(off) == pytest.approx(base)
    unknown = {**CFG, "claims": {**CFG["claims"], "model": "claude-new"}}
    assert pacer.cold_start_cost_per_card(unknown) == pytest.approx(base + 0.037)    # the default
    # a measured running cost wins
    assert pacer.plan_night(date(2026, 12, 1), 0.0, CFG, cost_per_card_usd=0.2).cost_per_card_usd == 0.2


def test_record_puts_numbers_on_the_stage():
    stage = {"counts": {"x": 1}}
    pacer.record(stage, pacer.plan_night(date(2026, 12, 1), 0.0, C, reached=100))
    assert stage["counts"]["pacer"]["cap_limited"] is True and stage["counts"]["x"] == 1


def test_underspent_month_never_dumps_the_pool_into_one_night():
    """Review of PR #73: with $10 spent by the 31st, the old cold start wrote the whole $15 pool
    (211 cards). Budget not needed is not spent: cold start writes the plain daily share's worth,
    and even known high demand stops at the ceiling."""
    p = pacer.plan_night(date(2026, 12, 31), 10.0, CFG)
    fixed, cpc = CFG["budget"]["fixed_per_night_usd"], pacer.cold_start_cost_per_card(CFG)
    daily = (25 - fixed * 31) / 31
    assert p.daily_share_usd == pytest.approx(daily)
    assert p.cards == int(daily / cpc) == 6
    binge = pacer.plan_night(date(2026, 12, 31), 10.0, CFG, reached=500)
    assert binge.allowance_usd == pytest.approx(3 * daily)
    assert binge.cards == binge.affordable == int(3 * daily / cpc) < 30
    assert binge.cap_limited and binge.limited_by == "ceiling"
    modest = pacer.plan_night(date(2026, 12, 31), 10.0, CFG, reached=2)
    assert modest.cards == 3                                            # demand rules: 2 x 1.5


def test_cold_start_respects_the_ceiling_and_the_pool():
    # a month with almost nothing left: cold start never exceeds the pool
    p = pacer.plan_night(date(2026, 12, 10), 29.9, C)
    assert p.cards == 0
    # a ceiling below the even share caps cold start too
    low = cfg(monthly_cap_usd=30.0, night_ceiling=0.5, cost_per_kept_card_usd=0.1, fixed_per_night_usd=0.0)
    q = pacer.plan_night(date(2026, 12, 1), 0.0, low)
    assert q.cards == int(0.5 * 30 / 31 / 0.1) == 4


def test_overspent_month_clamps_remaining_and_reserve():
    c = cfg(monthly_cap_usd=30.0, night_ceiling=3, cost_per_kept_card_usd=0.1, fixed_per_night_usd=0.5)
    p = pacer.plan_night(date(2026, 12, 20), 31.0, c, reached=3)
    assert p.reserve_usd == 0 and p.even_share_usd == 0 and p.allowance_usd == 0
    assert p.cards == 0 and p.cap_limited and p.limited_by == "month"


def test_negative_fixed_cost_is_clamped():
    c = cfg(monthly_cap_usd=30.0, night_ceiling=3, cost_per_kept_card_usd=0.1, fixed_per_night_usd=-1.0)
    p = pacer.plan_night(date(2026, 12, 20), 0.0, c)
    assert p.reserve_usd == 0 and p.daily_share_usd == pytest.approx(30 / 31)
    led = {"spend_items": {str(i): {"usd": -0.5, "kind": "triage", "day": f"2026-12-0{i}"} for i in range(1, 4)}}
    assert pacer.fixed_per_night(led, C) == 0.0
