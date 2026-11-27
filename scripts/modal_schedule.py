#!/usr/bin/env python3
"""
Schedule and budget logic for the Modal app (modal_app.py), kept free of
Modal itself so it can be tested anywhere.

One hourly Modal cron runs the dispatcher; it starts the (channel, slot)
jobs due that hour -- the same timetable the GitHub workflows had (UTC) --
but only when the channel actually has a video due that day.
"""
import importlib.util
import os
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)

CHANNEL_DIRS = {"main": "scripts", "aether": "aether", "hearth": "hearth", "horizon": "horizon",
                "manor": "manor", "resonance": "resonance", "sanctuary": "sanctuary"}

# (hour UTC, channel, slot): slot 0 = the feature, 1 = the Short.
SCHEDULE = (
    (0, "main", 0), (12, "main", 1),
    (2, "sanctuary", 0), (14, "sanctuary", 1),
    (5, "aether", 0), (17, "aether", 1),
    (7, "hearth", 0), (19, "hearth", 1),
    (9, "horizon", 0), (21, "horizon", 1),
    (10, "manor", 0), (22, "manor", 1),
    (11, "resonance", 0), (23, "resonance", 1),
)

# --- Budget -----------------------------------------------------------------
# Estimated Modal prices (Starter plan, per hour); check modal.com/pricing.
CPU_CORE_HOUR = 0.0000131 * 3600     # per physical core
MEM_GIB_HOUR = 0.00000222 * 3600
GPU_HOUR = {"T4": 0.000164 * 3600, "L4": 0.000222 * 3600}
FREE_CREDIT = 30.0
MAX_BILL = 10.0                       # the most you want to pay in a month
# Other projects pause a little before the cap; the YouTube channels
# (priority) keep running -- they need only ~$7-10 of usage a month.
PAUSE_AT = FREE_CREDIT + MAX_BILL - 5.0


def job_cost(seconds, cpu, memory_mib, gpu=None):
    """Estimated dollars for one container run."""
    hours = seconds / 3600
    cost = hours * (cpu * CPU_CORE_HOUR + memory_mib / 1024 * MEM_GIB_HOUR)
    if gpu:
        cost += hours * GPU_HOUR[gpu]
    return cost


def month_key(d=None):
    return (d or date.today()).strftime("%Y-%m")


def budget_allows(spent, priority):
    """May a job start, with `spent` dollars of usage so far this month?"""
    return priority or spent < PAUSE_AT


def load_themes(channel):
    folder = CHANNEL_DIRS[channel]
    path = os.path.join(ROOT, folder, "themes.py")
    spec = importlib.util.spec_from_file_location(f"{folder}_themes", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def jobs_at(hour):
    return [(ch, slot) for h, ch, slot in SCHEDULE if h == hour]


def due_jobs(hour, d):
    """[(channel, slot, theme_key, format)] that have a video to make."""
    sys.path.insert(0, HERE)
    import channel_kit as K
    out = []
    for ch, slot in jobs_at(hour):
        pick = K.scheduled_slot(load_themes(ch), d, slot)
        if pick is not None:
            theme, fmt, _vol = pick
            out.append((ch, slot, theme["key"], fmt))
    return out
