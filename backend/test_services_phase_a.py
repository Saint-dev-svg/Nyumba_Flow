"""Phase A: extracted service-level tests (no HTTP/JWT in service calls)."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from billing import generate_subscription_invoice_for_landlord
from extensions import db
from messaging import arrears_reminder_targets, send_arrears_reminders_for_landlord
from models import (
    Charge, Invoice, Lease, MessageLog, Property, Subscription, Tenant, Unit, User, WaterMeterReading,
)
from test_config import create_test_app
from utility_billing import generate_monthly_drafts_for_landlord


@pytest.fixture
def app():
    return create_test_app()


def make_landlord_with_lease(rent="10000.00", due=None, meter_reading=False):
    landlord = User(full_name="Svc Landlord", email=f"svc.{uuid.uuid4().hex}@example.com", role="landlord")
    landlord.set_password("SecurePassword123!")
    db.session.add(landlord)
    db.session.flush()
    prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
    db.session.add(prop)
    db.session.flush()
    unit = Unit(property_id=prop.id, unit_number="A1", bedrooms=1, monthly_rent=rent, is_active=True)
    tenant = Tenant(owner_id=landlord.id, full_name="Svc Tenant",
                    email=f"t.{uuid.uuid4().hex}@example.com", phone_number="254700000009")
    db.session.add_all([unit, tenant])
    db.session.flush()
    lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date(2026, 1, 1),
                  monthly_rent=rent, is_active=True)
    db.session.add(lease)
    db.session.flush()
    if meter_reading:
        db.session.add(WaterMeterReading(
            unit_id=unit.id, period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
            previous_reading=Decimal("0"), current_reading=Decimal("5"),
        ))
        db.session.flush()
    inv = None
    if due is not None:
        inv = Invoice(lease_id=lease.id, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28),
                      due_date=due, purpose="rent", status="issued")
        db.session.add(inv)
        db.session.flush()
        db.session.add(Charge(invoice_id=inv.id, category="rent", description="Rent", amount=rent))
    db.session.commit()
    return landlord, prop, unit, tenant, lease


def test_monthly_service_business_date_and_idempotence(app):
    with app.app_context():
        landlord, *_ = make_landlord_with_lease(meter_reading=True)
        result, error = generate_monthly_drafts_for_landlord(landlord.id, business_date=date(2026, 3, 15))
        assert error is None
        assert result["billing_month"] == "2026-03"
        assert result["period_start"] == "2026-03-01" and result["period_end"] == "2026-03-31"
        assert result["created_count"] == 2  # rent + utilities drafts (reading present)
        assert result["needs_reading_count"] == 0
        # Second run: idempotent, no duplicates.
        result2, error2 = generate_monthly_drafts_for_landlord(landlord.id, business_date=date(2026, 3, 20))
        assert error2 is None and result2["created_count"] == 0
        assert result2["already_existing_count"] >= 1


def test_monthly_service_landlord_isolation(app):
    with app.app_context():
        landlord_a, _, unit_a, _, _ = make_landlord_with_lease(meter_reading=True)
        landlord_b = User(full_name="Svc B", email=f"svcb.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord_b.set_password("SecurePassword123!")
        db.session.add(landlord_b)
        db.session.commit()
        # B has no leases: creates nothing, and must not touch A's drafts.
        result_b, error_b = generate_monthly_drafts_for_landlord(landlord_b.id, business_date=date(2026, 3, 15))
        assert error_b is None and result_b["created_count"] == 0
        result_a, _ = generate_monthly_drafts_for_landlord(landlord_a.id, business_date=date(2026, 3, 15))
        assert result_a["created_count"] == 2
        assert all(c["unit_id"] == unit_a.id for c in result_a["created_invoices"])


def test_monthly_service_invalid_month_error(app):
    with app.app_context():
        landlord, *_ = make_landlord_with_lease()
        result, error = generate_monthly_drafts_for_landlord(landlord.id, billing_month="2026-13")
        assert result is None and "billing_month" in error


def test_subscription_service_explicit_business_date_and_duplicate(app):
    with app.app_context():
        landlord, prop, unit, *_ = make_landlord_with_lease()
        unit2 = Unit(property_id=prop.id, unit_number="A2", bedrooms=1, monthly_rent="9000.00", is_active=True)
        db.session.add(unit2)
        db.session.commit()
        inv, created, error = generate_subscription_invoice_for_landlord(landlord.id, date(2026, 3, 15))
        assert error is None and created is True
        assert inv.period_start == date(2026, 3, 1) and inv.period_end == date(2026, 3, 31)
        assert inv.units_billed == 2 and Decimal(inv.amount_due) == Decimal("100.00")
        inv2, created2, error2 = generate_subscription_invoice_for_landlord(landlord.id, date(2026, 3, 28))
        assert error2 is None and created2 is False and inv2.id == inv.id


def test_subscription_service_cancelled_rejected(app):
    with app.app_context():
        landlord, *_ = make_landlord_with_lease()
        db.session.add(Subscription(landlord_id=landlord.id, status="cancelled", price_per_unit=Decimal("50")))
        db.session.commit()
        inv, created, error = generate_subscription_invoice_for_landlord(landlord.id, date(2026, 3, 15))
        assert inv is None and created is False and error == "cancelled"


def test_arrears_service_business_date_boundary_and_isolation(app):
    with app.app_context():
        landlord_a, _, _, tenant_a, _ = make_landlord_with_lease(due=date(2026, 3, 10))
        landlord_b, _, _, tenant_b, _ = make_landlord_with_lease(due=date(2026, 3, 10))
        # On the due date itself: not yet overdue (strict <).
        assert arrears_reminder_targets(landlord_a.id, date(2026, 3, 10)) == []
        # Day after: A's tenant targeted with balance, B's is not (isolation).
        logs = send_arrears_reminders_for_landlord(landlord_a.id, date(2026, 3, 11))
        db.session.commit()
        assert len(logs) == 1 and logs[0].tenant_id == tenant_a.id
        assert MessageLog.query.filter_by(landlord_id=landlord_b.id).count() == 0
        assert MessageLog.query.filter_by(landlord_id=landlord_a.id, tenant_id=tenant_b.id).count() == 0


def test_generate_monthly_endpoint_missing_billing_month_still_400(app):
    # Regression: missing billing_month must keep the legacy 400 (not 500).
    from flask_jwt_extended import create_access_token
    with app.app_context():
        landlord, *_ = make_landlord_with_lease()
        headers = {"Authorization": f"Bearer {create_access_token(identity=str(landlord.id))}"}
    with app.test_client() as client:
        resp = client.post("/api/invoices/generate-monthly", headers=headers, json={})
    assert resp.status_code == 400
    assert "billing_month" in resp.get_json()["error"]
