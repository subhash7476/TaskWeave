"""Daily and monthly spending budgets across all jobs (review item 4.2).

Every finished job whose CLI reports what it cost is added to ``spend.jsonl`` in the jobs folder: one
line per job, kept when retention removes the job folder, so a month's total stays right. A new job is
refused with ``budget_exceeded`` while today's (or this month's) total has reached its budget, and a
queued job that would start after that fails with the same reason. Days and months are this computer's
local calendar, because that is how people read a bill.

A running job is never stopped by a budget: the per-job cost cap (``TASKWEAVE_MAX_COST_USD``) is what
bounds one job, so a budget can be overshot by at most one job's cap per running job.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

LEDGER = "spend.jsonl"
_LOCK = threading.Lock()


def record(jobs_dir: Path, job_id: str, cost_usd: float, provider: str, when: datetime | None = None) -> None:
    """Add one finished job's cost. Best effort: a failed write is not a failed job."""
    when = (when or datetime.now().astimezone()).isoformat(timespec="seconds")
    line = json.dumps({"job_id": job_id, "finished_at": when, "cost_usd": round(float(cost_usd), 6),
                       "provider": provider}) + "\n"
    with _LOCK:
        with (Path(jobs_dir) / LEDGER).open("a", encoding="utf-8") as handle:
            handle.write(line)


def _entries(jobs_dir: Path):
    try:
        lines = (Path(jobs_dir) / LEDGER).read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        try:
            entry = json.loads(line)
            yield datetime.fromisoformat(entry["finished_at"]), float(entry["cost_usd"])
        except (ValueError, KeyError, TypeError):
            continue  # a damaged line never blocks a job


def spent_since(jobs_dir: Path, start: datetime) -> float:
    total = 0.0
    for when, cost in _entries(jobs_dir):
        if when.tzinfo is None:
            when = when.astimezone()
        if when >= start:
            total += cost
    return round(total, 4)


def period_starts(now: datetime | None = None) -> tuple[datetime, datetime]:
    """The start of today and of this month, in local time."""
    now = (now or datetime.now()).astimezone()
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    return day, day.replace(day=1)


def status(daily: float | None, monthly: float | None, jobs_dir: Path, now: datetime | None = None) -> dict[str, Any]:
    day, month = period_starts(now)
    spent_day, spent_month = spent_since(jobs_dir, day), spent_since(jobs_dir, month)
    return {
        "daily_budget_usd": daily, "spent_today_usd": spent_day,
        "monthly_budget_usd": monthly, "spent_this_month_usd": spent_month,
        "exhausted": exhausted_message(daily, monthly, spent_day, spent_month),
    }


def exhausted_message(daily: float | None, monthly: float | None, spent_day: float,
                      spent_month: float) -> str | None:
    if daily is not None and spent_day >= daily:
        return (f"The daily budget of ${daily:g} is used up (${spent_day:.2f} spent today). It resets at midnight; "
                "raise the daily budget in Settings (TASKWEAVE_DAILY_BUDGET_USD) to continue now.")
    if monthly is not None and spent_month >= monthly:
        return (f"The monthly budget of ${monthly:g} is used up (${spent_month:.2f} spent this month). It resets on "
                "the 1st; raise the monthly budget in Settings (TASKWEAVE_MONTHLY_BUDGET_USD) to continue now.")
    return None


def check(config: Any, jobs_dir: Path, now: Callable[[], datetime] | None = None) -> str | None:
    """The refusal message when a budget is used up, else None (also None when no budget is set)."""
    daily, monthly = getattr(config, "daily_budget_usd", None), getattr(config, "monthly_budget_usd", None)
    if daily is None and monthly is None:
        return None
    return status(daily, monthly, jobs_dir, now() if now else None)["exhausted"]
