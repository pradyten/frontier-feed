"""Budget pacer: how much tonight may spend and how many cards to write (plan section 1,
requirements §10, DECISIONS 2026-12-06).

The cap is monthly. Each night:
1. **Fixed costs first.** The rest of the month's fixed work (triage, the day-0 judge:
   `budget.fixed_per_night_usd` for every night after tonight) is set aside, and so is
   tonight's fixed work not yet in the ledger. What's left is the pool for cards.
2. **Even share** = the pool ÷ nights left in the month (tonight included). Budget a light night
   doesn't use stays in the pool, so later nights' even shares grow.
3. **Ceiling:** one night may spend at most `budget.night_ceiling` (3) × the month's plain daily
   share for cards, (cap − fixed for the month) ÷ days in the month, and never more than the pool.
   The ceiling is anchored to the plain daily share, not the even share: on the last night the
   even share is the whole pool, so a ceiling on it couldn't stop an underspent month from
   dumping its remainder into one night.
4. **Cards** = min(what tonight's allowance pays for at the cost per kept card, demand).
   Demand: items the reader reached per day recently × `cards.margin` (1.5×).
   Cold start (no usage yet): the even share's worth, at most the plain daily share's worth and the
   ceiling. Budget not needed is not spent: an underspent month leaves money unspent.

`cap_limited` is set when demand asks for more cards than the allowance pays for. The cards stage
records the plan on its stage (`record`), and the job raises the feed notice and a
`needs-decision` issue from it.

Pure functions, no I/O: the cards stage (#57) reads the ledger and usage and calls `plan_night`.
"""

from __future__ import annotations

import calendar
import math
from dataclasses import asdict, dataclass
from datetime import date

# Ledger spend kinds that count as fixed (non-card) work.
FIXED_KINDS = ("triage", "day0_judge", "claims_reserve")


@dataclass(frozen=True)
class NightPlan:
    night: str
    cap_usd: float
    spent_usd: float               # the month so far, from the ledger
    nights_left: int               # tonight included
    reserve_usd: float             # fixed costs set aside for the nights after tonight
    tonight_fixed_usd: float       # tonight's fixed work not yet in the ledger
    even_share_usd: float          # pool for cards ÷ nights left
    daily_share_usd: float         # (cap − fixed for the month) ÷ days in the month; the ceiling's base
    allowance_usd: float           # what tonight's cards may spend (ceiling and pool applied)
    cost_per_card_usd: float
    affordable: int                # cards the allowance (with the ceiling) pays for
    demand: int | None             # reached per day × margin; None at cold start
    cards: int                     # cards to write tonight
    cap_limited: bool              # demand wanted more than the budget allows
    limited_by: str | None         # "ceiling" (tonight's share) or "month" (the pool) when limited

    def as_log(self) -> dict:
        """Numbers only (run log and stage counts)."""
        d = asdict(self)
        return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in d.items()}


def nights_left(today: date) -> int:
    """Nights left in the month, tonight included."""
    return calendar.monthrange(today.year, today.month)[1] - today.day + 1


def demand(reached_per_day: float | None, margin: float) -> int | None:
    """Cards wanted: recent items reached per day × margin, rounded up. None = cold start."""
    if reached_per_day is None:
        return None
    return math.ceil(max(0.0, reached_per_day) * margin)


def reached_per_day(daily_reached: list[int], window_days: int) -> float | None:
    """Mean items reached per day over the last `window_days` days that have usage (the phone's
    synced gestures, M1b). None when there is no usage yet: cold start."""
    recent = daily_reached[-window_days:] if window_days > 0 else []
    return sum(recent) / len(recent) if recent else None


def plan_night(today: date, spent_usd: float, cfg: dict, *, reached: float | None = None,
               cost_per_card_usd: float | None = None, tonight_fixed_usd: float = 0.0,
               fixed_per_night_usd: float | None = None) -> NightPlan:
    """Tonight's card budget and card count.

    spent_usd: the month's spend so far (ledger `spend_usd`, adjustments included).
    reached: items reached per day recently (`reached_per_day`); None = cold start.
    cost_per_card_usd: the running cost per kept card (cards stage, from the ledger; it includes the
        claims check, booked as card spend); defaults to config `budget.cost_per_kept_card_usd`
        plus the claims check's estimate (`cold_start_cost_per_card`).
    tonight_fixed_usd: tonight's fixed work not yet booked in the ledger.
    fixed_per_night_usd: measured fixed cost per night (`fixed_per_night`); defaults to config.
    """
    b = cfg["budget"]
    cap = float(b["monthly_cap_usd"])
    cpc = float(cost_per_card_usd if cost_per_card_usd is not None else cold_start_cost_per_card(cfg))
    if cpc <= 0:
        raise ValueError("cost per card must be positive")
    fixed = max(0.0, float(fixed_per_night_usd if fixed_per_night_usd is not None
                           else b["fixed_per_night_usd"]))
    left = nights_left(today)
    days = calendar.monthrange(today.year, today.month)[1]
    remaining = max(0.0, cap - max(0.0, spent_usd))
    reserve = min(remaining, fixed * (left - 1))
    pool = max(0.0, remaining - reserve - max(0.0, tonight_fixed_usd))
    even = pool / left
    daily = max(0.0, cap - fixed * days) / days         # the plain daily share for cards
    by_ceiling = float(b["night_ceiling"]) * daily
    allowance = min(pool, by_ceiling)
    # a hair under the allowance, so float rounding can't buy a card the budget can't
    affordable = int(math.floor(allowance / cpc + 1e-9))
    want = demand(reached, float(cfg["cards"]["margin"]))
    if want is None:                                    # cold start
        cards = int(math.floor(min(even, daily, allowance) / cpc + 1e-9))
    else:
        cards = min(affordable, want)
    limited = want is not None and want > affordable
    limited_by = None
    if limited:
        limited_by = "ceiling" if by_ceiling < pool else "month"
    return NightPlan(night=today.isoformat(), cap_usd=cap, spent_usd=round(spent_usd, 4), nights_left=left,
                     reserve_usd=reserve, tonight_fixed_usd=max(0.0, tonight_fixed_usd), even_share_usd=even,
                     daily_share_usd=daily, allowance_usd=allowance, cost_per_card_usd=cpc, affordable=affordable, demand=want,
                     cards=cards, cap_limited=limited, limited_by=limited_by)


def cold_start_cost_per_card(cfg: dict) -> float:
    """Cost per kept card before the month has measured one: V7's measured cost
    (`budget.cost_per_kept_card_usd`) plus the claims check's estimate for its model (#38), when on."""
    c = cfg.get("claims") or {}
    est = c.get("est_usd_per_card") or {}
    extra = float(est.get(c.get("model"), est.get("default", 0.0))) if c.get("enabled", True) and est else 0.0
    return float(cfg["budget"]["cost_per_kept_card_usd"]) + extra


def fixed_per_night(ledger: dict, cfg: dict) -> float:
    """Measured fixed spend per night this month (ledger entries of FIXED_KINDS over the nights
    they fell on); the config estimate until three nights are measured."""
    items = [x for x in (ledger.get("spend_items") or {}).values() if x.get("kind") in FIXED_KINDS]
    days = {x["day"] for x in items}
    if len(days) < 3:
        return float(cfg["budget"]["fixed_per_night_usd"])
    return max(0.0, sum(x["usd"] for x in items) / len(days))


def record(stage: dict, plan: NightPlan) -> None:
    """Put the plan on the cards stage, where the run log and the cap alert read it."""
    stage.setdefault("counts", {})["pacer"] = plan.as_log()
