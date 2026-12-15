"""M3: scheduler loop due-math, tick execution, shutdown, run-once CLI."""
import threading
import uuid
from datetime import date, datetime, timedelta

import pytest

import app as app_module
import scheduler_jobs
import scheduler_main
from extensions import db
from models import ScheduledJobRun, User
from scheduler_jobs import run_registered_job
from scheduler_main import due_occurrences, main, run_loop
from test_config import create_test_app
from zoneinfo import ZoneInfo

NAIROBI = ZoneInfo("Africa/Nairobi")


@pytest.fixture
def app():
    return create_test_app()


def _clear_occurrence(job_name, scheduled_for):
    """Remove prior runs' rows for this occurrence (shared test DB)."""
    ScheduledJobRun.query.filter_by(job_name=job_name, scheduled_for=scheduled_for).delete()
    db.session.commit()


def at(day, hh, mm):
    return datetime(day.year, day.month, day.day, hh, mm, tzinfo=NAIROBI)


def test_due_occurrences_before_first_job():
    # message-outbox is due from midnight; nothing else before 00:05.
    assert due_occurrences(at(date(2026, 3, 15), 0, 4)) == [
        ("message-outbox", date(2026, 3, 15))
    ]
    assert due_occurrences(at(date(2026, 3, 15), 0, 0)) == [
        ("message-outbox", date(2026, 3, 15))
    ]


def test_due_occurrences_each_window():
    day = date(2026, 3, 15)
    names = lambda now: [(n, d) for n, d in due_occurrences(now)]
    assert names(at(day, 0, 6)) == [("message-outbox", day), ("monthly-drafts", day)]
    assert names(at(day, 0, 10)) == [
        ("message-outbox", day),
        ("monthly-drafts", day),
        ("subscription-invoices", date(2026, 3, 1)),  # monthly occurrence keyed to period start
    ]
    assert names(at(day, 9, 0)) == [
        ("message-outbox", day),
        ("monthly-drafts", day),
        ("subscription-invoices", date(2026, 3, 1)),
        ("subscription-lifecycle", day),
        ("rent-due-reminders", day),
        ("arrears-reminders", day),
    ]
    assert ("subscription-dunning", day) in names(at(day, 9, 30))
    assert ("rent-due-reminders", day) not in names(at(day, 7, 59))
    assert ("rent-due-reminders", day) in names(at(day, 8, 0))


def test_due_occurrences_subscription_month_boundary():
    due = due_occurrences(at(date(2026, 4, 1), 0, 10))
    assert ("subscription-invoices", date(2026, 4, 1)) in due
    due_prev = due_occurrences(at(date(2026, 3, 31), 23, 59))
    assert ("subscription-invoices", date(2026, 3, 1)) in due_prev
    assert ("subscription-invoices", date(2026, 4, 1)) not in due_prev


def test_loop_executes_due_job_once_and_stops_gracefully(app, monkeypatch):
    calls = []
    stop = threading.Event()
    original = scheduler_jobs.JOB_REGISTRY["arrears-reminders"]

    def fake_job(business_date):
        calls.append(business_date)
        stop.set()  # request shutdown mid-tick: loop must finish tick then exit
        return {"sent": 1}

    monkeypatch.setitem(scheduler_jobs.JOB_REGISTRY, "arrears-reminders", fake_job)
    monkeypatch.setitem(scheduler_jobs.JOB_REGISTRY, "monthly-drafts", lambda bd: {"created": 0})
    monkeypatch.setitem(scheduler_jobs.JOB_REGISTRY, "subscription-invoices", lambda bd: {"created": 0})
    # Unique occurrence date per run avoids shared-DB collisions with
    # occurrences already succeeded by earlier runs of this test.
    future = date(2099, 1, 15) + timedelta(days=uuid.uuid4().int % 300)
    with app.app_context():
        _clear_occurrence("arrears-reminders", future)
        _clear_occurrence("monthly-drafts", future)
        _clear_occurrence("subscription-invoices", future.replace(day=1))
        ticks = run_loop(
            stop_event=stop,
            now_fn=lambda: at(future, 10, 0),
            tick_seconds=0,
        )
    assert ticks == 1
    assert calls == [future]
    with app.app_context():
        runs = ScheduledJobRun.query.filter_by(job_name="arrears-reminders", scheduled_for=future).all()
        assert len(runs) == 1 and runs[0].status == "succeeded"


def test_loop_max_ticks_and_duplicate_skip(app, monkeypatch):
    calls = []
    monkeypatch.setitem(
        scheduler_jobs.JOB_REGISTRY, "monthly-drafts",
        lambda bd: calls.append(bd) or {"created": 0},
    )
    future = date(2099, 2, 20) + timedelta(days=uuid.uuid4().int % 300)
    with app.app_context():
        _clear_occurrence("monthly-drafts", future)
        ticks = run_loop(now_fn=lambda: at(future, 8, 0), tick_seconds=0, max_ticks=2)
    assert ticks == 2
    assert calls == [future]  # second tick: occurrence already succeeded → skipped


def test_monthly_drafts_landlord_failure_fails_occurrence_then_retry(app, monkeypatch):
    real_service = scheduler_jobs.generate_monthly_drafts_for_landlord
    state = {"failed_once": False}

    def flaky(landlord_id, **kwargs):
        if not state["failed_once"]:
            state["failed_once"] = True
            return None, "simulated landlord failure"
        return real_service(landlord_id, **kwargs)

    monkeypatch.setattr(scheduler_jobs, "generate_monthly_drafts_for_landlord", flaky)
    occurrence = date(2099, 3, 1) + timedelta(days=uuid.uuid4().int % 300)
    with app.app_context():
        landlord = User(full_name="M3 Retry Landlord", email=f"m3.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.commit()
        monkeypatch.setattr(scheduler_jobs, "_landlord_ids", lambda: [landlord.id])
        _clear_occurrence("monthly-drafts", occurrence)
        with pytest.raises(RuntimeError, match="failed for landlords"):
            run_registered_job("monthly-drafts", occurrence)
        run = ScheduledJobRun.query.filter_by(
            job_name="monthly-drafts", scheduled_for=occurrence).one()
        assert run.status == "failed" and "failed for landlords" in run.error
        # Retry same occurrence: services are idempotent, gaps fill, run succeeds.
        result = run_registered_job("monthly-drafts", occurrence)
        assert result.outcome == "succeeded"
        run = db.session.get(ScheduledJobRun, run.id)
        assert run.counts["previous_attempts"][0]["status"] == "failed"


def test_run_once_cli(app, monkeypatch, capsys):
    monkeypatch.setattr(app_module, "create_app", lambda *a, **k: app)
    monkeypatch.setattr(scheduler_jobs, "_landlord_ids", lambda: [])
    cli_day = date(2200, 4, 15) + timedelta(days=uuid.uuid4().int % 300)
    with app.app_context():
        _clear_occurrence("monthly-drafts", cli_day)
    rc = main(["run-once", "monthly-drafts", "--date", cli_day.isoformat()])
    assert rc == 0
    out = capsys.readouterr().out
    assert '"monthly-drafts"' in out and '"outcome": "succeeded"' in out


def test_run_once_cli_unknown_job_rejected(app):
    with pytest.raises(SystemExit) as excinfo:
        main(["run-once", "not-a-job"])
    assert excinfo.value.code == 2
