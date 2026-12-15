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
