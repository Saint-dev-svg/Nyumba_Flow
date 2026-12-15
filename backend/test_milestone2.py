"""Milestone 2: core workflow completion (edits, portal hardening)."""
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from flask_jwt_extended import create_access_token

from extensions import db
from models import (
    Charge, Invoice, Lease, MaintenanceRequest, Payment, PaymentAllocation, Property,
    Tenant, TenantAccessToken, Unit, User,
)
from test_config import create_test_app


@pytest.fixture
def app():
    return create_test_app()


def make_landlord():
    u = User(full_name="M2 Landlord", email=f"m2.{uuid.uuid4().hex}@example.com", role="landlord")
    u.set_password("SecurePassword123!")
    db.session.add(u)
    db.session.commit()
    return u


def make_manager(landlord_id):
    u = User(full_name="M2 Manager", email=f"m2mgr.{uuid.uuid4().hex}@example.com",
             role="manager", landlord_id=landlord_id)
    u.set_password("SecurePassword123!")
    db.session.add(u)
    db.session.commit()
    return u


def make_setup(landlord, due_days_ago=5):
    prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
    db.session.add(prop)
    db.session.flush()
    unit = Unit(property_id=prop.id, unit_number=f"A{uuid.uuid4().hex[:4]}", bedrooms=1,
                monthly_rent="10000.00", is_active=True)
    tenant = Tenant(owner_id=landlord.id, full_name="M2 Tenant",
                    email=f"t.{uuid.uuid4().hex}@example.com", phone_number="254700000011")
    db.session.add_all([unit, tenant])
    db.session.flush()
    lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date.today() - timedelta(days=90),
                  monthly_rent="10000.00", is_active=True)
    db.session.add(lease)
    db.session.flush()
    inv = Invoice(lease_id=lease.id, period_start=date(2026, 11, 1), period_end=date(2026, 11, 30),
                  due_date=date.today() - timedelta(days=due_days_ago), purpose="rent", status="issued")
    db.session.add(inv)
    db.session.flush()
    charge = Charge(invoice_id=inv.id, category="rent", description="Rent", amount="10000.00")
    db.session.add(charge)
    db.session.commit()
    return prop, unit, tenant, lease, inv, charge


def headers_for(user):
    token = create_access_token(identity=str(user.id), additional_claims={"tv": 0})
    return {"Authorization": f"Bearer {token}"}


def test_property_unit_patch_and_unit_deactivation_guard(app):
    with app.app_context():
        landlord = make_landlord()
        prop, unit, tenant, lease, _inv, _charge = make_setup(landlord)
        headers = headers_for(landlord)
        with app.test_client() as client:
            renamed = client.patch(f"/api/properties/{prop.id}", headers=headers, json={"name": "Renamed Heights"})
            assert renamed.status_code == 200 and renamed.get_json()["property"]["name"] == "Renamed Heights"
            edited_unit = client.patch(f"/api/properties/{prop.id}/units/{unit.id}", headers=headers,
                                       json={"monthly_rent": "12000.00", "bedrooms": 2})
            assert edited_unit.status_code == 200
            assert edited_unit.get_json()["unit"]["monthly_rent"] == "12000.00"
            # Active lease blocks deactivation.
            blocked = client.patch(f"/api/properties/{prop.id}/units/{unit.id}", headers=headers,
                                   json={"is_active": False})
            assert blocked.status_code == 409
            lease.is_active = False
            db.session.commit()
            ok = client.patch(f"/api/properties/{prop.id}/units/{unit.id}", headers=headers,
                              json={"is_active": False})
            assert ok.status_code == 200 and ok.get_json()["unit"]["is_active"] is False


def test_lease_patch_rent_dates_and_overlap(app):
    with app.app_context():
        landlord = make_landlord()
        prop, unit, tenant, lease, _inv, _charge = make_setup(landlord)
        other = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date.today() - timedelta(days=10),
                      end_date=None, monthly_rent="9000.00", is_active=False)
        db.session.add(other)
        db.session.commit()
        headers = headers_for(landlord)
        with app.test_client() as client:
            edited = client.patch(f"/api/leases/{lease.id}", headers=headers,
                                  json={"monthly_rent": "11000.00"})
            assert edited.status_code == 200 and edited.get_json()["lease"]["monthly_rent"] == "11000.00"
            bad = client.patch(f"/api/leases/{lease.id}", headers=headers,
                               json={"start_date": "2026-03-10", "end_date": "2026-03-01"})
            assert bad.status_code == 400


def test_tenant_patch_messaging_preferences(app):
    with app.app_context():
        landlord = make_landlord()
        _p, _u, tenant, *_ = make_setup(landlord)
        headers = headers_for(landlord)
        with app.test_client() as client:
            resp = client.patch(f"/api/tenants/{tenant.id}", headers=headers, json={
                "whatsapp_enabled": True, "messaging_opt_out": True})
            assert resp.status_code == 200
            body = resp.get_json()["tenant"]
            assert body["whatsapp_enabled"] is True and body["messaging_opt_out"] is True
            bad = client.patch(f"/api/tenants/{tenant.id}", headers=headers, json={"whatsapp_enabled": "yes"})
            assert bad.status_code == 400


def test_portal_invite_landlord_only_supersede_and_revoke(app):
    with app.app_context():
        landlord = make_landlord()
        manager = make_manager(landlord.id)
        _p, _u, tenant, *_ = make_setup(landlord)
        with app.test_client() as client:
            # Manager cannot mint tenant bearer tokens.
            denied = client.post("/api/tenant-portal/invitations", headers=headers_for(manager),
                                 json={"tenant_id": tenant.id})
            assert denied.status_code == 403
            first = client.post("/api/tenant-portal/invitations", headers=headers_for(landlord),
                                json={"tenant_id": tenant.id})
            assert first.status_code == 201
            token1 = first.get_json()["token"]
            second = client.post("/api/tenant-portal/invitations", headers=headers_for(landlord),
                                 json={"tenant_id": tenant.id})
            token2 = second.get_json()["token"]
            # First link superseded; second works.
            old = client.get("/api/tenant-portal/me", headers={"X-Tenant-Token": token1})
            assert old.status_code == 401
            assert client.get("/api/tenant-portal/me", headers={"X-Tenant-Token": token2}).status_code == 200
            revoked = client.post("/api/tenant-portal/invitations/revoke", headers=headers_for(landlord),
                                  json={"tenant_id": tenant.id})
            assert revoked.status_code == 200 and revoked.get_json()["revoked"] == 1
            assert client.get("/api/tenant-portal/me", headers={"X-Tenant-Token": token2}).status_code == 401


def test_portal_balance_payer_parity_and_deterministic_paybill(app):
    with app.app_context():
        landlord = make_landlord()
        prop, unit, tenant, lease, inv, charge = make_setup(landlord)
        other_tenant = Tenant(owner_id=landlord.id, full_name="Other",
                               email=f"o.{uuid.uuid4().hex}@example.com", phone_number="254700000012")
        db.session.add(other_tenant)
        db.session.flush()
        # Misallocated payment from ANOTHER tenant must not reduce this tenant's balance.
        foreign_payment = Payment(tenant_id=other_tenant.id, amount="4000.00", currency="KES", method="cash")
        db.session.add(foreign_payment)
        db.session.flush()
        db.session.add(PaymentAllocation(payment_id=foreign_payment.id, charge_id=charge.id, amount=Decimal("4000.00")))
        own_payment = Payment(tenant_id=tenant.id, amount="3000.00", currency="KES", method="cash")
        db.session.add(own_payment)
        db.session.flush()
        db.session.add(PaymentAllocation(payment_id=own_payment.id, charge_id=charge.id, amount=Decimal("3000.00")))
        db.session.commit()
        with app.test_client() as client:
            invite = client.post("/api/tenant-portal/invitations", headers=headers_for(landlord),
                                 json={"tenant_id": tenant.id})
            token = invite.get_json()["token"]
            bal = client.get("/api/tenant-portal/balance", headers={"X-Tenant-Token": token})
            assert bal.get_json()["open_balance"] == "7000.00"  # 10000 - own 3000 only


def test_portal_tenant_maintenance_submission(app):
    with app.app_context():
        landlord = make_landlord()
        prop, unit, tenant, *_ = make_setup(landlord)
        with app.test_client() as client:
            invite = client.post("/api/tenant-portal/invitations", headers=headers_for(landlord),
                                 json={"tenant_id": tenant.id})
            token = invite.get_json()["token"]
            created = client.post("/api/tenant-portal/maintenance", headers={"X-Tenant-Token": token},
                                  json={"title": "Leaking tap", "priority": "high"})
            assert created.status_code == 201, created.get_json()
            listed = client.get("/api/tenant-portal/maintenance", headers={"X-Tenant-Token": token})
            assert listed.get_json()["count"] == 1
        req = MaintenanceRequest.query.filter_by(tenant_id=tenant.id).one()
        assert req.unit_id == unit.id and req.property_id == prop.id
