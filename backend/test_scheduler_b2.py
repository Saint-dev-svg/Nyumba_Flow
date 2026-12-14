"""Phase B2: scheduled-job execution layer (locks, recovery, retries)."""
import threading
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

import messaging as messaging_module
from extensions import db
from models import MessageLog, ScheduledJobRun, Tenant, User
from scheduler_jobs import JOB_REGISTRY, run_registered_job, run_scheduled_job
from test_config import create_test_app
from test_scheduler_b1 import CountingDeliver


@pytest.fixture
def app():
    return create_test_app()


def job_name(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def test_successful_execution_recorded(app):
    calls = []
    with app.app_context():
        result = run_scheduled_job(
            job_name("ok"), date(2026, 3, 1),
            lambda bd: calls.append(bd) or {"processed": 2},
        )
        assert result.outcome == "succeeded" and result.counts == {"processed": 2}
        run = db.session.get(ScheduledJobRun, result.run_id)
        assert run.status == "succeeded"
        assert run.started_at is not None and run.finished_at is not None
        assert run.counts == {"processed": 2} and run.error is None
    assert calls == [date(2026, 3, 1)]


def test_failed_execution_recorded_and_lock_released(app):
    name = job_name("fail")
    attempts = {"n": 0}

    def flaky(bd):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("boom-error")
        return {"processed": 1}

    with app.app_context():
        with pytest.raises(RuntimeError, match="boom-error"):
            run_scheduled_job(name, date(2026, 3, 1), flaky)
        run = ScheduledJobRun.query.filter_by(job_name=name).one()
        assert run.status == "failed" and "boom-error" in run.error
        assert run.finished_at is not None
        # Lock was released despite the exception: immediate retry executes.
        result = run_scheduled_job(name, date(2026, 3, 1), flaky)
        assert result.outcome == "succeeded"
        run = db.session.get(ScheduledJobRun, result.run_id)
        assert run.counts["processed"] == 1
        # Prior failure preserved in history, not erased.
        assert run.counts["previous_attempts"][0]["status"] == "failed"
        assert "boom-error" in run.counts["previous_attempts"][0]["error"]


def test_duplicate_occurrence_skipped_after_success(app):
    name = job_name("dup")
    calls = []
    with app.app_context():
        r1 = run_scheduled_job(name, date(2026, 3, 1), lambda bd: calls.append(1) or {"n": 1})
        r2 = run_scheduled_job(name, date(2026, 3, 1), lambda bd: calls.append(2) or {"n": 2})
        assert r1.outcome == "succeeded"
        assert r2.outcome == "skipped_duplicate" and r2.run_id == r1.run_id
    assert calls == [1]  # second execution never ran the job


def test_concurrent_execution_only_one_runs(app):
    name = job_name("race")
    entered = threading.Event()
    release = threading.Event()
    outcomes = {}

    def slow(bd):
        entered.set()
        release.wait(timeout=15)
        return {"done": True}

    def worker(key):
        with app.app_context():
            outcomes[key] = run_scheduled_job(name, date(2026, 3, 1), slow).outcome

    t1 = threading.Thread(target=worker, args=("a",))
    t1.start()
    assert entered.wait(timeout=10)  # A holds the advisory lock, mid-execution
    t2 = threading.Thread(target=worker, args=("b",))
    t2.start()
    t2.join(timeout=15)
    assert outcomes.get("b") == "skipped_locked"  # B did NOT recover A's live run
    release.set()
    t1.join(timeout=15)
    assert outcomes.get("a") == "succeeded"
    with app.app_context():
        assert ScheduledJobRun.query.filter_by(job_name=name).count() == 1


def test_abandoned_running_run_recovered(app):
    name = job_name("abandoned")
    with app.app_context():
        stale = ScheduledJobRun(
            job_name=name, scheduled_for=date(2026, 3, 1), status="running",
            started_at=datetime.now(timezone.utc) - timedelta(hours=6),
        )
        db.session.add(stale)
        db.session.commit()
        # No contender holds the lock → abandoned, safe to recover+execute.
        result = run_scheduled_job(name, date(2026, 3, 1), lambda bd: {"recovered_run": True})
        assert result.outcome == "succeeded"
        run = db.session.get(ScheduledJobRun, result.run_id)
        assert run.status == "succeeded"
        assert run.counts["recovered_abandoned"] is True
        assert run.counts["previous_attempts"][0]["status"] == "running"


def test_failed_run_retry_is_safe_no_duplicate_side_effects(app):
    # Job fn uses B1 message idempotency: provider fails first run, succeeds on retry.
    deliver_calls = {"n": 0}

    our_phone = f"2547{uuid.uuid4().int % 100000000:08d}"

    def flaky_deliver(channel, recipient, text):
        if recipient != our_phone:
            return "sent", "pid-other", None  # other landlords' tenants in shared test DB
        deliver_calls["n"] += 1
        if deliver_calls["n"] == 1:
            return "failed", None, "provider down"
        return "sent", "pid-2", None

    import messaging as msg
    original = msg._deliver
    msg._deliver = flaky_deliver
    try:
        name = job_name("arrears-retry")
        JOB_REGISTRY[name] = JOB_REGISTRY["arrears-reminders"]
        business_date = date(2026, 3, 11)
        with app.app_context():
            landlord = User(full_name="B2 Landlord", email=f"b2.{uuid.uuid4().hex}@example.com", role="landlord")
            landlord.set_password("SecurePassword123!")
            db.session.add(landlord)
            db.session.flush()
            tenant = Tenant(owner_id=landlord.id, full_name="B2 Tenant",
                            email=f"t.{uuid.uuid4().hex}@example.com", phone_number=our_phone,
                            whatsapp_enabled=False)
            db.session.add(tenant)
            db.session.flush()
            from models import Charge, Invoice, Lease, Property, Unit
            prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
            db.session.add(prop)
            db.session.flush()
            unit = Unit(property_id=prop.id, unit_number="A1", bedrooms=1, monthly_rent="10000.00", is_active=True)
            db.session.add(unit)
            db.session.flush()
            lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date(2026, 1, 1),
                          monthly_rent="10000.00", is_active=True)
            db.session.add(lease)
            db.session.flush()
            inv = Invoice(lease_id=lease.id, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28),
                          due_date=date(2026, 3, 10), purpose="rent", status="issued")
            db.session.add(inv)
            db.session.flush()
            db.session.add(Charge(invoice_id=inv.id, category="rent", description="Rent", amount="10000.00"))
            db.session.commit()

            # Occurrence 1: job succeeds as execution; message delivery fails.
            r1 = run_registered_job(name, business_date)
            assert r1.outcome == "succeeded" and r1.counts["failed"] >= 1
            log = MessageLog.query.filter_by(landlord_id=landlord.id).one()
            assert log.status == "failed"

            # Retry the same occurrence's work directly (new run row deleted to
            # simulate job-level retry): message retries in place, one row total.
            db.session.delete(db.session.get(ScheduledJobRun, r1.run_id))
            db.session.commit()
            r2 = run_registered_job(name, business_date)
            assert r2.outcome == "succeeded" and r2.counts["sent"] >= 1
            logs = MessageLog.query.filter_by(landlord_id=landlord.id).all()
            assert len(logs) == 1 and logs[0].id == log.id and logs[0].status == "sent"
    finally:
        msg._deliver = original


def test_registered_jobs_present(app):
    assert {"monthly-drafts", "arrears-reminders", "subscription-invoices"} <= set(JOB_REGISTRY)
