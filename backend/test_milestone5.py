"""M5: message outbox flush + Daraja E2E script (mocked provider only)."""
import uuid
from datetime import date, timedelta

import pytest

import daraja_e2e
import messaging as messaging_module
from extensions import db
from messaging import flush_queued_messages, send_tenant_message
from models import MessageLog, Property, PropertyPayBillConfiguration, Tenant, User
from test_config import create_test_app


@pytest.fixture
def app():
    return create_test_app()


def make_tenant(app):
    with app.app_context():
        landlord = User(full_name="M5 Landlord", email=f"m5.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.flush()
        tenant = Tenant(owner_id=landlord.id, full_name="M5 Tenant",
                        email=f"t.{uuid.uuid4().hex}@example.com",
                        phone_number=f"2547{uuid.uuid4().int % 100000000:08d}", whatsapp_enabled=False)
        db.session.add(tenant)
        db.session.commit()
        # Shared test DB accumulates queued/failed rows from prior runs;
        # flush(limit=100) oldest-first would never reach this test's rows.
        MessageLog.query.filter(MessageLog.status.in_(("queued", "failed"))).delete(
            synchronize_session=False)
        db.session.commit()
        return landlord.id, tenant.id


def test_queued_message_body_persisted_and_flushed(app, monkeypatch):
    landlord_id, tenant_id = make_tenant(app)
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        # Webhook unset (env) -> _deliver returns queued; body must persist.
        log = send_tenant_message(landlord_id, tenant, "rent_due", {"amount": "5000", "due_date": "2026-03-01"})
        db.session.commit()
        assert log.status == "queued" and log.body and "5000" in log.body
        log_id = log.id

    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("sent", "pid-outbox", None))
    with app.app_context():
        counts = messaging_module.flush_queued_messages()
        row = db.session.get(MessageLog, log_id)
        assert row.status == "sent" and row.provider_message_id == "pid-outbox"
        assert row.sent_at is not None
    assert counts["sent"] >= 1


def test_outbox_flush_failure_marks_failed(app, monkeypatch):
    landlord_id, tenant_id = make_tenant(app)
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        log = send_tenant_message(landlord_id, tenant, "rent_due", {"amount": "10"})
        db.session.commit()
        log_id = log.id
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("failed", None, "provider down"))
    with app.app_context():
        counts = messaging_module.flush_queued_messages()
        row = db.session.get(MessageLog, log_id)
        assert row.status == "failed" and "provider down" in row.error
    assert counts["failed"] >= 1


def test_outbox_legacy_queued_without_body_fails_explicitly(app):
    landlord_id, tenant_id = make_tenant(app)
    with app.app_context():
        legacy = MessageLog(
            landlord_id=landlord_id, tenant_id=tenant_id, channel="sms",
            template="rent_due", recipient="254700000000", status="queued",
        )
        db.session.add(legacy)
        db.session.commit()
        legacy_id = legacy.id
        counts = messaging_module.flush_queued_messages()
        row = db.session.get(MessageLog, legacy_id)
        assert row.status == "failed" and "no stored body" in row.error
    assert counts["failed"] >= 1


def test_message_outbox_registered_job(app, monkeypatch):
    from scheduler_jobs import JOB_REGISTRY, run_registered_job
    assert "message-outbox" in JOB_REGISTRY
    landlord_id, tenant_id = make_tenant(app)
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        log = send_tenant_message(landlord_id, tenant, "rent_due", {"amount": "10"})
        db.session.commit()
        log_id = log.id
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("sent", "pid-job", None))
    occurrence = date(2200, 1, 1) + timedelta(days=uuid.uuid4().int % 300)
    with app.app_context():
        result = run_registered_job("message-outbox", occurrence)
        assert result.outcome == "succeeded"
        assert db.session.get(MessageLog, log_id).status == "sent"


def test_daraja_e2e_script_uses_register_fn(app):
    with app.app_context():
        landlord = User(full_name="E2E Landlord", email=f"e2e.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.flush()
        prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
        db.session.add(prop)
        db.session.flush()
        conf = PropertyPayBillConfiguration(
            property_id=prop.id, business_shortcode=str(600000 + uuid.uuid4().int % 899999),
            account_reference_type="unit_number", is_active=True)
        db.session.add(conf)
        db.session.commit()
        seen = {}

        def fake_register(configuration):
            seen["id"] = configuration.id
            return {"success": True, "environment": "sandbox", "configuration_id": configuration.id}

        result = daraja_e2e.run_e2e(conf.id, register_fn=fake_register)
        assert result["success"] is True and seen["id"] == conf.id
        missing = daraja_e2e.run_e2e(999999999, register_fn=fake_register)
        assert missing["success"] is False


def test_failed_keyed_message_retried_in_place(app, monkeypatch):
    landlord_id, tenant_id = make_tenant(app)
    key = f"retry:{tenant_id}:{uuid.uuid4().hex}"
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        log = send_tenant_message(landlord_id, tenant, "rent_due", {"amount": "10"}, idempotency_key=key)
        db.session.commit()
        log_id = log.id
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("failed", None, "down"))
    with app.app_context():
        messaging_module.flush_queued_messages()
        assert db.session.get(MessageLog, log_id).status == "failed"
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("sent", "pid-retry", None))
    with app.app_context():
        counts = messaging_module.flush_queued_messages()
        row = db.session.get(MessageLog, log_id)
        assert counts["sent"] >= 1
        assert row.status == "sent" and row.provider_message_id == "pid-retry"
        assert MessageLog.query.filter_by(idempotency_key=key).count() == 1


def test_keyless_failed_and_sent_not_reselected(app, monkeypatch):
    landlord_id, tenant_id = make_tenant(app)
    calls = []
    monkeypatch.setattr(
        messaging_module, "_deliver",
        lambda c, r, t: calls.append((c, r)) or ("failed", None, "down"),
    )
    with app.app_context():
        tenant = db.session.get(Tenant, tenant_id)
        keyless = send_tenant_message(landlord_id, tenant, "rent_due", {"amount": "10"})
        db.session.commit()
        keyless_id = keyless.id
    assert calls  # initial attempt happened
    calls.clear()
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: calls.append((c, r)) or ("sent", "pid-x", None))
    with app.app_context():
        messaging_module.flush_queued_messages()
        assert db.session.get(MessageLog, keyless_id).status == "failed"  # not retried
    assert calls == []  # provider never called for keyless-failed or sent rows


def test_commit_failure_isolated_per_row(app, monkeypatch):
    landlord_id, tenant_id = make_tenant(app)
    other_id, other_tenant_id = make_tenant(app)
    with app.app_context():
        t1 = db.session.get(Tenant, tenant_id)
        t2 = db.session.get(Tenant, other_tenant_id)
        log1 = send_tenant_message(landlord_id, t1, "rent_due", {"amount": "10"})
        log2 = send_tenant_message(other_id, t2, "rent_due", {"amount": "20"})
        db.session.commit()
        id1, id2 = log1.id, log2.id
    monkeypatch.setattr(messaging_module, "_deliver", lambda c, r, t: ("sent", "pid-ok", None))
    from sqlalchemy.exc import OperationalError
    original_commit = db.session.commit
    state = {"fail_next": True}

    def flaky_commit():
        if state["fail_next"]:
            state["fail_next"] = False
            raise OperationalError("COMMIT", {}, Exception("simulated commit failure"))
        return original_commit()

    monkeypatch.setattr(db.session, "commit", flaky_commit)
    try:
        with app.app_context():
            counts = messaging_module.flush_queued_messages()
            row1 = db.session.get(MessageLog, id1)
            row2 = db.session.get(MessageLog, id2)
            assert row1.status == "failed" and "Outbox commit failed" in (row1.error or "")
            assert row2.status == "sent"
            assert counts["commit_failures"] == 1
    finally:
        monkeypatch.setattr(db.session, "commit", original_commit)
