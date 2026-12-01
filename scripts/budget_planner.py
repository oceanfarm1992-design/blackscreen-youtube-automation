"""Month-end budget planner: how much of the month's free Modal credit is
left over, and how to split it between new pictures and new music.

Runs in the cloud (modal_app.budget_planner, started by the dispatcher on the
second-last day of the month), so it works with every PC switched off. It only
spends credit that is certain to be spare:

    spare = credit left - (days left x typical daily cost x 1.5) - safety margin

Pictures get up to half (pictures for uploads further ahead, which next
month's batch then doesn't have to make); music gets whatever pictures did not
use. Nothing is spent below MIN_SPEND. All money values are US dollars.
"""
from __future__ import annotations

import calendar
import statistics
from dataclasses import dataclass
from datetime import date, datetime

MONTHLY_CREDIT = 30.0   # Modal Starter plan's free credit per month (shared workspace)
SAFETY_MARGIN = 2.0     # always left unspent
DAILY_HEADROOM = 1.5    # the rest of the month may cost 1.5x a typical day
MIN_DAILY_COST = 0.5    # never assume a day costs less than this
MIN_SPEND = 1.0         # not worth starting GPUs for less
PICTURE_SHARE = 0.5     # pictures' share of the spare credit
PLANNER_HOUR = 6        # UTC, on the second-last day of the month


@dataclass(frozen=True)
class Plan:
    credit_left: float
    reserve: float
    spare: float
    pictures: float
    music: float
    reason: str


def is_planner_day(day: date) -> bool:
    """The second-last day of the month (29th/30th/27th...)."""
    last = calendar.monthrange(day.year, day.month)[1]
    return day.day == last - 1


def days_left(now: datetime) -> float:
    """Days from `now` to the end of the month (UTC)."""
    last = calendar.monthrange(now.year, now.month)[1]
    end = datetime(now.year, now.month, last, 23, 59, 59, tzinfo=now.tzinfo)
    return max((end - now).total_seconds() / 86400, 0.0)


def typical_daily_cost(daily_costs: list[float]) -> float:
    """Median of recent full days, so one-off jobs (the monthly picture batch,
    a music top-up) don't inflate it."""
    if not daily_costs:
        return MIN_DAILY_COST * 2
    return max(statistics.median(daily_costs), MIN_DAILY_COST)


def plan(credit_used: float, daily_costs: list[float], now: datetime,
         credit: float = MONTHLY_CREDIT) -> Plan:
    """How much spare credit to spend now, split into pictures and music."""
    credit_left = max(credit - credit_used, 0.0)
    reserve = days_left(now) * typical_daily_cost(daily_costs) * DAILY_HEADROOM + SAFETY_MARGIN
    spare = round(max(credit_left - reserve, 0.0), 2)
    if spare < MIN_SPEND:
        return Plan(credit_left, reserve, spare, 0.0, 0.0,
                    f"only ${spare:.2f} spare (under ${MIN_SPEND:.2f}): nothing made")
    pictures = round(spare * PICTURE_SHARE, 2)
    return Plan(credit_left, reserve, spare, pictures, round(spare - pictures, 2),
                f"${spare:.2f} spare: pictures up to ${pictures:.2f}, then music")


def music_budget(p: Plan, picture_cost: float) -> float:
    """Music gets the spare credit pictures did not use."""
    return round(max(p.spare - max(picture_cost, 0.0), 0.0), 2) if p.spare >= MIN_SPEND else 0.0
