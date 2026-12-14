"""Phase B1: ScheduledJobRun model, migration, message idempotency."""
import importlib.util
import threading
import time
import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

import messaging as messaging_module
from extensions import db
from messaging import send_tenant_message
from models import MessageLog, ScheduledJobRun, Tenant, User
from test_config import create_test_app
from test_migrations import migration_schema, run_migration

MIGRATION_PATH = (
    Path(__file__).parent / "migrations" / "versions"
    / "f1a2b3c4d5e6_phase_b1_job_runs_message_idempotency.py"
)
SPEC = importlib.util.spec_from_file_location("phase_b1_migration", MIGRATION_PATH)
B1_MIGRATION = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(B1_MIGRATION)


@pytest.fixture
def app():
    return create_test_app()


def make_tenant(app, *, whatsapp=True, opt_out=False):
    with app.app_context():
        landlord = User(full_name="B1 Landlord", email=f"b1.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.flush()
        tenant = Tenant(
            owner_id=landlord.id, full_name="B1 Tenant",
            email=f"t.{uuid.uuid4().hex}@example.com", phone_number="254700000007",
            whatsapp_enabled=whatsapp, messaging_opt_out=opt_out,
        )
        db.session.add(tenant)
        db.session.commit()
        return landlord.id, tenant.id


class CountingDeliver:
    def __init__(self, delay=0.0):
        self.calls = []
        self.lock = threading.Lock()
        self.started = threading.Event()
        self.delay = delay

    def __call__(self, channel, recipient, text):
        with self.lock:
            self.calls.append((channel, recipient))
        self.started.set()
        if self.delay:
            time.sleep(self.delay)
        return "sent", "provider-1", None


# --- ScheduledJobRun model ---------------------------------------------------

def test_scheduled_job_run_create_and_unique_occurrence(app):
    with app.app_context():
        job_name = f"monthly-drafts-{uuid.uuid4().hex[:8]}"
        run = ScheduledJobRun(job_name=job_name, scheduled_for=date(2026, 3, 1), status="running")
        db.session.add(run)
        db.session.commit()
        run.status = "succeeded"
        run.counts = {"created": 3}
        db.session.commit()
        dup = ScheduledJobRun(job_name=job_name, scheduled_for=date(2026, 3, 1))
        db.session.add(dup)
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


def test_scheduled_job_run_status_constraint(app):
    with app.app_context():
        db.session.add(ScheduledJobRun(
            job_name="bad-status", scheduled_for=date(2026, 3, 1), status="banana"))
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()


# --- Message idempotency ------------------------------------------------------

def test_no_key_behavior_unchanged(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    landlord_id, tenant_id = make_tenant(app)
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        log1 = send_tenant_message(landlord_id, tenant, "rent_due", {"amount": "100"})
        log2 = send_tenant_message(landlord_id, tenant, "rent_due", {"amount": "100"})
        db.session.commit()
        assert log1.id != log2.id and log1.idempotency_key is None
        assert len(deliver.calls) == 2  # no dedupe without a key


def test_duplicate_key_no_second_provider_send(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    landlord_id, tenant_id = make_tenant(app)
    key = f"overdue:{tenant_id}:2026-03-11"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        first = send_tenant_message(landlord_id, tenant, "overdue", {"amount": "100"}, idempotency_key=key)
        db.session.commit()
        second = send_tenant_message(landlord_id, tenant, "overdue", {"amount": "100"}, idempotency_key=key)
        db.session.commit()
        assert second.id == first.id
        assert len(deliver.calls) == 1
        assert MessageLog.query.filter_by(idempotency_key=key).count() == 1


def test_duplicate_key_preserves_caller_transaction(app, monkeypatch):
    # A rejected duplicate must not roll back unrelated caller work.
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    landlord_id, tenant_id = make_tenant(app)
    key = f"txn:{tenant_id}:{uuid.uuid4().hex}"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        first = send_tenant_message(landlord_id, tenant, "overdue", {"amount": "100"}, idempotency_key=key)
        db.session.commit()
        # Caller-owned pending work in the same transaction:
        marker_job = f"caller-marker-{uuid.uuid4().hex[:8]}"
        marker = ScheduledJobRun(job_name=marker_job, scheduled_for=date(2026, 3, 11))
        db.session.add(marker)
        db.session.flush()
        dup = send_tenant_message(landlord_id, tenant, "overdue", {"amount": "100"}, idempotency_key=key)
        assert dup.id == first.id
        db.session.commit()  # caller's marker must survive and commit
        assert ScheduledJobRun.query.filter_by(job_name=marker_job).count() == 1
        assert len(deliver.calls) == 1


def test_concurrent_same_key_sends_once(app, monkeypatch):
    deliver = CountingDeliver(delay=0.4)
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    landlord_id, tenant_id = make_tenant(app)
    key = f"race:{tenant_id}:{uuid.uuid4().hex}"
    results = {}

    def worker(name):
        with app.app_context():
            tenant = db.session.get(Tenant, tenant_id)
            log = send_tenant_message(
                landlord_id, tenant, "overdue", {"amount": "100"}, idempotency_key=key)
            db.session.commit()
            results[name] = log.id

    t1 = threading.Thread(target=worker, args=("a",))
    t1.start()
    assert deliver.started.wait(timeout=10)  # A claimed the key and is sending
    t2 = threading.Thread(target=worker, args=("b",))
    t2.start()
    t1.join(timeout=20)
    t2.join(timeout=20)
    assert not t1.is_alive() and not t2.is_alive()
    assert results["a"] == results["b"]
    assert len(deliver.calls) == 1


def test_opt_out_with_key_still_skipped(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    landlord_id, tenant_id = make_tenant(app, opt_out=True)
    key = f"optout:{tenant_id}:{uuid.uuid4().hex}"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        log = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        assert log.status == "skipped"
        assert len(deliver.calls) == 0


# --- Migration upgrade/downgrade (disposable schema) ---------------------------

def test_b1_migration_upgrade_downgrade(migration_schema):
    engine, schema = migration_schema
    with engine.begin() as connection:
        connection.execute(text(f'SET LOCAL search_path TO "{schema}"'))
        connection.execute(text("""
            CREATE TABLE message_logs (
                id INTEGER PRIMARY KEY,
                landlord_id INTEGER NOT NULL,
                tenant_id INTEGER,
                channel VARCHAR(20) NOT NULL,
                template VARCHAR(50) NOT NULL,
                recipient VARCHAR(120),
                status VARCHAR(20) NOT NULL DEFAULT 'queued',
                provider_message_id VARCHAR(120),
                error TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                sent_at TIMESTAMPTZ,
                CONSTRAINT ck_message_log_channel CHECK (channel IN ('whatsapp', 'sms', 'email')),
                CONSTRAINT ck_message_log_status CHECK (status IN ('queued', 'sent', 'failed', 'skipped'))
            )
        """))
        connection.execute(text("""
            INSERT INTO message_logs (id, landlord_id, channel, template)
            VALUES (1, 1, 'sms', 'rent_due')
        """))

        run_migration(connection, B1_MIGRATION.upgrade)
        # Existing rows preserved, key NULL; new table + unique index present.
        assert connection.execute(text("SELECT idempotency_key FROM message_logs")).fetchall() == [(None,)]
        assert connection.execute(text(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = :s AND table_name = 'scheduled_job_runs'"
        ), {"s": schema}).scalar_one() == 1
        assert connection.execute(text(
            "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = :s AND indexname = 'ix_message_logs_idempotency_key'"
        ), {"s": schema}).scalar_one() == 1
        connection.execute(text("""
            INSERT INTO scheduled_job_runs (job_name, scheduled_for, status)
            VALUES ('monthly-drafts', '2026-03-01', 'running')
        """))
        with pytest.raises(IntegrityError):
            with connection.begin_nested():
                connection.execute(text("""
                    INSERT INTO scheduled_job_runs (job_name, scheduled_for, status)
                    VALUES ('monthly-drafts', '2026-03-01', 'running')
                """))

        run_migration(connection, B1_MIGRATION.downgrade)
        assert connection.execute(text(
            "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = :s AND table_name = 'scheduled_job_runs'"
        ), {"s": schema}).scalar_one() == 0
        assert connection.execute(text(
            "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = :s AND table_name = 'message_logs' AND column_name = 'idempotency_key'"
        ), {"s": schema}).scalar_one() == 0
        # Pre-existing message survived the round trip.
        assert connection.execute(text("SELECT COUNT(*) FROM message_logs")).scalar_one() == 1


def test_failed_delivery_retryable_in_place(app, monkeypatch):
    attempts = {"n": 0}

    def flaky(channel, recipient, text):
        attempts["n"] += 1
        if attempts["n"] == 1:
            return "failed", None, "temporary provider outage"
        return "sent", "provider-retry-1", None

    monkeypatch.setattr(messaging_module, "_deliver", flaky)
    landlord_id, tenant_id = make_tenant(app, whatsapp=False)  # SMS only: one attempt per call
    key = f"retry:{tenant_id}:{uuid.uuid4().hex}"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        first = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        assert first.status == "failed"
        second = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        assert second.id == first.id  # same row retried in place
        assert second.status == "sent" and second.provider_message_id == "provider-retry-1"
        assert second.error is None
        assert attempts["n"] == 2
        assert MessageLog.query.filter_by(idempotency_key=key).count() == 1


def test_failed_delivery_retry_failure_stays_retryable(app, monkeypatch):
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("failed", None, "still down"))
    landlord_id, tenant_id = make_tenant(app, whatsapp=False)
    key = f"retryfail:{tenant_id}:{uuid.uuid4().hex}"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        first = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        second = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        assert second.id == first.id and second.status == "failed"
        assert MessageLog.query.filter_by(idempotency_key=key).count() == 1


def test_queued_duplicate_not_retried(app, monkeypatch):
    deliver = CountingDeliver()
    def queued_deliver(channel, recipient, text):
        deliver(channel, recipient, text)
        return "queued", None, None

    monkeypatch.setattr(messaging_module, "_deliver", queued_deliver)
    landlord_id, tenant_id = make_tenant(app, whatsapp=False)
    key = f"queued:{tenant_id}:{uuid.uuid4().hex}"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        first = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        assert first.status == "queued"
        second = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        assert second.id == first.id and len(deliver.calls) == 1


def test_placeholder_channel_never_persisted(app, monkeypatch):
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("sent", "pid-1", None))
    landlord_id, tenant_id = make_tenant(app, whatsapp=True)
    key = f"chan:{tenant_id}:{uuid.uuid4().hex}"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        log = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
        db.session.commit()
        persisted = MessageLog.query.filter_by(idempotency_key=key).one()
        assert persisted.channel == "whatsapp"  # not the "sms" claim placeholder


def test_winner_rollback_lets_loser_claim_and_send(app, monkeypatch):
    deliver = CountingDeliver(delay=0.4)
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    landlord_id, tenant_id = make_tenant(app, whatsapp=False)
    key = f"rollback:{tenant_id}:{uuid.uuid4().hex}"
    results = {}

    def winner():
        with app.app_context():
            tenant = db.session.get(Tenant, tenant_id)
            send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
            db.session.rollback()  # claim discarded; provider already accepted (at-least-once)
            results["winner"] = "rolled-back"

    def loser():
        with app.app_context():
            tenant = db.session.get(Tenant, tenant_id)
            log = send_tenant_message(landlord_id, tenant, "overdue", {}, idempotency_key=key)
            db.session.commit()
            results["loser"] = log.id

    t1 = threading.Thread(target=winner)
    t1.start()
    assert deliver.started.wait(timeout=10)  # winner claimed + provider accepted
    t2 = threading.Thread(target=loser)
    t2.start()
    t1.join(timeout=20)
    t2.join(timeout=20)
    assert not t1.is_alive() and not t2.is_alive()
    with app.app_context():
        rows = MessageLog.query.filter_by(idempotency_key=key).all()
        assert len(rows) == 1 and rows[0].id == results["loser"]
    # Winner's provider call happened before its rollback; loser re-sent: 2 total.
    assert len(deliver.calls) == 2
