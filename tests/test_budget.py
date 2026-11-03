"""Daily and monthly budgets across all jobs (review item 4.2)."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest
from conftest import wait_for

from taskweave_mcp import budget
from taskweave_mcp.config import ConfigError, load_config
from taskweave_mcp.jobs import JobError, JobManager


def test_the_ledger_sums_today_and_this_month_in_local_time(tmp_path):
    now = datetime(2026, 11, 15, 12, 0).astimezone()
    budget.record(tmp_path, "a" * 32, 1.5, "claude", when=now - timedelta(hours=1))
    budget.record(tmp_path, "b" * 32, 2.0, "claude", when=now - timedelta(days=3))
    budget.record(tmp_path, "c" * 32, 4.0, "claude", when=now - timedelta(days=40))
    (tmp_path / budget.LEDGER).open("a", encoding="utf-8").write("not json\n")  # ignored, never blocks
    state = budget.status(daily=1.0, monthly=10.0, jobs_dir=tmp_path, now=now)
    assert state["spent_today_usd"] == 1.5 and state["spent_this_month_usd"] == 3.5
    assert "daily budget of $1 is used up ($1.50 spent today)" in state["exhausted"]
    assert budget.status(None, 3.0, tmp_path, now)["exhausted"].startswith("The monthly budget of $3 is used up")
    assert budget.status(2.0, 10.0, tmp_path, now)["exhausted"] is None


def test_budgets_are_settings_with_checked_values(make_config, monkeypatch, tmp_path, fake_bin, workspace):
    env = {"TASKWEAVE_WORKSPACE": str(workspace), "TASKWEAVE_CLAUDE_BIN": fake_bin,
           "TASKWEAVE_JOBS_DIR": str(tmp_path / "jobs"), "TASKWEAVE_DAILY_BUDGET_USD": "5",
           "TASKWEAVE_MONTHLY_BUDGET_USD": "50.5"}
    cfg = load_config(env)
    assert cfg.daily_budget_usd == 5.0 and cfg.monthly_budget_usd == 50.5
    with pytest.raises(ConfigError, match="TASKWEAVE_DAILY_BUDGET_USD must be a number"):
        load_config({**env, "TASKWEAVE_DAILY_BUDGET_USD": "lots"})
    with pytest.raises(ConfigError, match="more than 0"):
        load_config({**env, "TASKWEAVE_MONTHLY_BUDGET_USD": "0"})


def test_a_finished_job_records_its_cost_and_a_used_up_budget_refuses_the_next(make_config, monkeypatch):
    monkeypatch.setenv("FAKE_CLAUDE_COST", "0.75")
    m = JobManager(make_config(daily_budget_usd=0.5), poll_interval=0.05)
    try:
        job_id = m.submit("x")["job_id"]
        assert wait_for(lambda: m.get_status(job_id)["status"] == "completed", 20)
        meta = json.loads((m.jobs_dir / job_id / "metadata.json").read_text(encoding="utf-8"))
        assert meta["cost_usd"] == 0.75
        lines = (m.jobs_dir / budget.LEDGER).read_text(encoding="utf-8").splitlines()
        assert json.loads(lines[0])["job_id"] == job_id
        with pytest.raises(JobError) as caught:
            m.submit("another")
        assert caught.value.code == "budget_exceeded" and "resets at midnight" in str(caught.value)
        assert len(m.list_jobs()) == 1, "a refused job leaves nothing behind"
    finally:
        m.close()


def test_a_queued_job_fails_when_the_budget_is_used_up_before_it_starts(make_config, monkeypatch, tmp_path):
    m = JobManager(make_config(daily_budget_usd=1.0), poll_interval=0.05, start_watchdog=False)
    try:
        monkeypatch.setattr(m, "_dispatch", lambda: None)  # keep it queued
        job_id = m.submit("x")["job_id"]
        budget.record(m.jobs_dir, "f" * 32, 2.0, "claude", when=datetime.now(timezone.utc))
        m._launch(job_id)
        status = m.get_status(job_id)
        assert status["status"] == "failed" and status["reason"] == "budget_exceeded"
    finally:
        m.close()


def test_the_first_run_test_task_is_never_refused_by_a_budget(make_config):
    m = JobManager(make_config(daily_budget_usd=0.01), poll_interval=0.05, start_watchdog=False)
    try:
        budget.record(m.jobs_dir, "e" * 32, 5.0, "claude")
        with pytest.raises(JobError, match="budget"):
            m.submit("x")
        assert m.submit("Reply with exactly TASKWEAVE_TEST_OK.", tool_free=True)["job_id"]  # its own small cap
    finally:
        m.close()


def test_no_budget_set_means_no_check(tmp_path):
    class Cfg:
        daily_budget_usd = None
        monthly_budget_usd = None

    assert budget.check(Cfg(), tmp_path) is None


def test_health_shows_spending_and_warns_when_a_budget_is_used_up(make_config):
    from taskweave_mcp import health

    cfg = make_config(daily_budget_usd=1.0, monthly_budget_usd=20.0)
    cfg.jobs_dir.mkdir(parents=True, exist_ok=True)
    lines = health._budget_lines(cfg)
    assert lines == ["Spent today: $0.00 of $1", "Spent this month: $0.00 of $20"]
    budget.record(cfg.jobs_dir, "d" * 32, 1.25, "claude")
    check = health._settings_check("profile", [], [], cfg)
    assert check["status"] == health.WARN and "used up" in check["summary"]
    assert any(line.startswith("Spent today: $1.25") for line in check["details"])
