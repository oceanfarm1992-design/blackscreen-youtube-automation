"""Month-end budget planner: spends only spare free credit, never more."""
import os
import sys
from datetime import date, datetime, timezone

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO, "scripts"))

import budget_planner as BP  # noqa: E402


def _at(y, m, d, h=6):
    return datetime(y, m, d, h, tzinfo=timezone.utc)


def test_runs_on_the_second_last_day_of_every_month():
    assert BP.is_planner_day(date(2026, 12, 30))
    assert BP.is_planner_day(date(2027, 2, 27))
    assert BP.is_planner_day(date(2028, 2, 28))      # leap year
    assert BP.is_planner_day(date(2027, 4, 29))
    assert not BP.is_planner_day(date(2026, 12, 31))
    assert not BP.is_planner_day(date(2026, 12, 24))


def test_spends_only_what_is_left_after_the_reserve():
    # $18 used, ~$0.6 a day, 1.75 days left -> reserve ~1.6 + 2 margin.
    p = BP.plan(18.0, [0.6, 0.55, 0.7, 0.6, 0.65, 0.6, 3.5], _at(2026, 12, 30))
    assert p.credit_left == 12.0
    assert 3.5 < p.reserve < 4.0
    assert abs(p.spare - (12.0 - p.reserve)) < 0.01
    assert p.pictures == round(p.spare * BP.PICTURE_SHARE, 2)
    assert abs(p.pictures + p.music - p.spare) < 0.011


def test_one_off_big_day_does_not_inflate_the_reserve():
    calm = BP.plan(10.0, [0.6] * 7, _at(2026, 12, 30))
    with_batch = BP.plan(10.0, [0.6] * 6 + [4.0], _at(2026, 12, 30))
    assert calm.reserve == with_batch.reserve


def test_nothing_is_made_when_the_credit_is_nearly_used():
    p = BP.plan(27.5, [0.6] * 7, _at(2026, 12, 30))
    assert p.spare < BP.MIN_SPEND and p.pictures == 0 and p.music == 0
    assert BP.music_budget(p, 0.0) == 0.0
    over = BP.plan(31.0, [0.6] * 7, _at(2026, 12, 30))
    assert over.credit_left == 0 and over.spare == 0


def test_never_assumes_a_day_is_cheaper_than_the_floor():
    p = BP.plan(10.0, [0.01] * 7, _at(2026, 12, 30))
    assert p.reserve >= BP.days_left(_at(2026, 12, 30)) * BP.MIN_DAILY_COST * BP.DAILY_HEADROOM
    assert BP.plan(10.0, [], _at(2026, 12, 30)).reserve > p.reserve - 0.01


def test_music_gets_what_pictures_did_not_use():
    p = BP.plan(15.0, [0.6] * 7, _at(2026, 12, 30))
    assert BP.music_budget(p, 0.0) == p.spare
    assert BP.music_budget(p, p.pictures) == round(p.spare - p.pictures, 2)
    assert BP.music_budget(p, p.spare + 5) == 0.0


def test_dispatcher_starts_the_planner_on_its_day_and_hour():
    src = open(os.path.join(REPO, "modal_app.py"), encoding="utf-8").read()
    assert "if hour == BP.PLANNER_HOUR and BP.is_planner_day(today):" in src
    assert "budget_planner.spawn()" in src


def test_picture_top_up_stays_inside_its_budget():
    src = open(os.path.join(REPO, "modal_app.py"), encoding="utf-8").read()
    ns = {}
    for name in ("PICTURE_RATE_PER_S", "PICTURE_STARTUP_S", "PICTURE_SAFETY"):
        line = next(ln for ln in src.splitlines() if ln.startswith(name + " ="))
        exec(line, ns)  # noqa: S102 -- constants from our own file
    seconds = 3.0 * ns["PICTURE_SAFETY"] / ns["PICTURE_RATE_PER_S"] - ns["PICTURE_STARTUP_S"]
    cost = (seconds + ns["PICTURE_STARTUP_S"]) * ns["PICTURE_RATE_PER_S"]
    assert cost <= 3.0
    assert 2.0 < ns["PICTURE_RATE_PER_S"] * 3600 < 3.0   # L40S container ~$2.40/h
