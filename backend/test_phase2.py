"""Phase 2: tenant portal, managers, operations, exports, subscription billing."""
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from decimal import Decimal
from flask_jwt_extended import create_access_token

import operations as ops_module
from extensions import db
from models import (
    Charge, Deposit, Expense, Invoice, Lease, MaintenanceRequest, Payment,
    Property, PropertyPayBillConfiguration, Receipt, Subscription, Tenant,
    TenantAccessToken, Unit, User,
)
from test_config import create_test_app


@pytest.fixture
def app():
    return create_test_app()


def make_landlord():
    u = User(full_name="P2 Landlord", email=f"p2.{uuid.uuid4().hex}@example.com", role="landlord")
    u.set_password("SecurePassword123!")
    db.session.add(u)
    db.session.commit()
    return u


def make_property_unit_tenant_lease(landlord_id, *, rent="10000.00", overdue=True, suffix=""):
    prop = Property(owner_id=landlord_id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
    db.session.add(prop)
    db.session.flush()
    unit = Unit(property_id=prop.id, unit_number=f"U{suffix}{uuid.uuid4().hex[:4]}",
                bedrooms=1, monthly_rent=rent, is_active=True)
    tenant = Tenant(owner_id=landlord_id, full_name="P2 Tenant",
                    email=f"t{suffix}.{uuid.uuid4().hex}@example.com", phone_number="254700000001")
    db.session.add_all([unit, tenant])
    db.session.flush()
    lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date.today() - timedelta(days=90),
                  monthly_rent=rent, is_active=True)
    db.session.add_all([lease])
    db.session.flush()
    inv = Invoice(lease_id=lease.id, period_start=date.today() - timedelta(days=30),
                  period_end=date.today() - timedelta(days=1),
                  due_date=date.today() - timedelta(days=5) if overdue else date.today() + timedelta(days=5),
                  purpose="rent", status="issued")
    db.session.add(inv)
    db.session.flush()
    charge = Charge(invoice_id=inv.id, category="rent", description="Rent", amount=rent)
    db.session.add(charge)
    db.session.commit()
    return prop, unit, tenant, lease, inv, charge


@pytest.fixture
def ctx(app):
    with app.app_context():
        landlord = make_landlord()
        prop, unit, tenant, lease, inv, charge = make_property_unit_tenant_lease(landlord.id)
        token = create_access_token(identity=str(landlord.id), additional_claims={"tv": 0})
        yield {
            "landlord_id": landlord.id, "property_id": prop.id, "unit_id": unit.id,
            "tenant_id": tenant.id, "lease_id": lease.id, "charge_id": charge.id,
            "headers": {"Authorization": f"Bearer {token}"},
        }


def test_same_tenant_email_allowed_under_two_landlords(app):
    with app.app_context():
        l1, l2 = make_landlord(), make_landlord()
        email = f"shared.{uuid.uuid4().hex}@example.com"
        t1 = Tenant(owner_id=l1.id, full_name="Shared", email=email)
        t2 = Tenant(owner_id=l2.id, full_name="Shared", email=email)
        db.session.add_all([t1, t2])
        db.session.commit()
        # duplicate under same landlord still rejected by unique constraint
        dup = Tenant(owner_id=l1.id, full_name="Dup", email=email)
        db.session.add(dup)
        with pytest.raises(Exception):
            db.session.commit()
        db.session.rollback()


def test_tenant_portal_flow(app, ctx):
    # landlord PayBill config so balance shows it
    with app.app_context():
        conf = PropertyPayBillConfiguration(property_id=ctx["property_id"], business_shortcode=str(600000 + (uuid.uuid4().int % 99999)),
                                            account_reference_type="unit_number", is_active=True)
        db.session.add(conf)
        db.session.commit()
        unit_number = db.session.get(Unit, ctx["unit_id"]).unit_number
    with app.test_client() as client:
        invite = client.post("/api/tenant-portal/invitations", headers=ctx["headers"],
                             json={"tenant_id": ctx["tenant_id"]})
        assert invite.status_code == 201, invite.get_json()
        raw = invite.get_json()["token"]
        th = {"X-Tenant-Token": raw}
        me = client.get("/api/tenant-portal/me", headers=th)
        assert me.status_code == 200 and me.get_json()["tenant"]["id"] == ctx["tenant_id"]
        bal = client.get("/api/tenant-portal/balance", headers=th)
        body = bal.get_json()
        assert body["open_balance"] == "10000.00"
        assert body["paybill"]["business_shortcode"]
        assert body["paybill"]["account_reference"] == unit_number
        stmt = client.get("/api/tenant-portal/statement", headers=th)
        assert stmt.get_json()["open_balance"] == "10000.00"
        bad = client.get("/api/tenant-portal/me", headers={"X-Tenant-Token": "bogus"})
        assert bad.status_code == 401


def test_manager_provisioning_scoped_and_deactivation(app, ctx):
    with app.test_client() as client:
        created = client.post("/api/auth/managers", headers=ctx["headers"], json={
            "full_name": "Mgr", "email": f"mgr.{uuid.uuid4().hex}@example.com",
            "password": "ManagerPassword123!"})
        assert created.status_code == 201, created.get_json()
        mgr = created.get_json()["manager"]
        login = client.post("/api/auth/login", json={"email": mgr["email"], "password": "ManagerPassword123!"})
        assert login.status_code == 200
        mtoken = {"Authorization": f"Bearer {login.get_json()['access_token']}"}
        props = client.get("/api/properties", headers=mtoken)
        assert props.status_code == 200
        assert any(p["id"] == ctx["property_id"] for p in props.get_json()["properties"])
        # manager cannot provision managers or see subscription billing
        assert client.post("/api/auth/managers", headers=mtoken, json={
            "full_name": "X", "email": f"x.{uuid.uuid4().hex}@example.com",
            "password": "ManagerPassword123!"}).status_code == 403
        assert client.get("/api/billing/subscription", headers=mtoken).status_code == 403
        # deactivate -> login blocked
        off = client.patch(f"/api/auth/managers/{mgr['id']}", headers=ctx["headers"], json={"is_active": False})
        assert off.status_code == 200
        again = client.post("/api/auth/login", json={"email": mgr["email"], "password": "ManagerPassword123!"})
        assert again.status_code == 401


def test_operations_deposit_expense_maintenance_vacancies(app, ctx):
    with app.test_client() as client:
        dep = client.post("/api/operations/deposits", headers=ctx["headers"],
                          json={"lease_id": ctx["lease_id"], "amount": "10000.00"})
        assert dep.status_code == 201, dep.get_json()
        dep_id = dep.get_json()["deposit"]["id"]
        resolved = client.patch(f"/api/operations/deposits/{dep_id}", headers=ctx["headers"],
                                json={"status": "applied"})
        assert resolved.get_json()["deposit"]["status"] == "applied"
        again = client.patch(f"/api/operations/deposits/{dep_id}", headers=ctx["headers"],
                             json={"status": "refunded"})
        assert again.status_code == 409

        exp = client.post("/api/operations/expenses", headers=ctx["headers"], json={
            "property_id": ctx["property_id"], "category": "repairs", "amount": "2500.00",
            "incurred_on": "2026-12-01"})
        assert exp.status_code == 201

        maint = client.post("/api/operations/maintenance", headers=ctx["headers"], json={
            "property_id": ctx["property_id"], "unit_id": ctx["unit_id"],
            "title": "Leaking tap", "priority": "high"})
        assert maint.status_code == 201
        mid = maint.get_json()["request"]["id"]
        done = client.patch(f"/api/operations/maintenance/{mid}", headers=ctx["headers"], json={"status": "done"})
        assert done.get_json()["request"]["status"] == "done"

        vac = client.get("/api/operations/vacancies", headers=ctx["headers"])
        ids = [v["unit_id"] for v in vac.get_json()["vacancies"]]
        assert ctx["unit_id"] not in ids  # occupied by active lease


def test_csv_exports_and_email_receipt(app, ctx, monkeypatch):
    sent = {}
    monkeypatch.setattr(ops_module, "send_email", lambda to, subj, body: sent.update(to=to) or True)
    with app.app_context():
        payment = Payment(tenant_id=ctx["tenant_id"], amount="10000.00", currency="KES",
                          method="M-pesa", reference="QKTEST123")
        payment.receipt = Receipt(receipt_number=f"NF-{uuid.uuid4().hex[:8].upper()}",
                                  recipient_name="P2 Tenant", amount="10000.00", currency="KES")
        db.session.add(payment)
        db.session.commit()
        pid = payment.id
    with app.test_client() as client:
        inv_csv = client.get("/api/operations/exports/invoices.csv", headers=ctx["headers"])
        assert inv_csv.status_code == 200 and "text/csv" in inv_csv.mimetype
        assert "10000.00" in inv_csv.get_data(as_text=True)
        pay_csv = client.get("/api/operations/exports/payments.csv", headers=ctx["headers"])
        assert "QKTEST123" in pay_csv.get_data(as_text=True)
        emailed = client.post(f"/api/payments/{pid}/receipt/email", headers=ctx["headers"])
        assert emailed.status_code == 200 and emailed.get_json()["sent"] is True
        assert "to" in sent


def test_subscription_generate_pay_and_grace_block(app, ctx):
    with app.test_client() as client:
        sub = client.get("/api/billing/subscription", headers=ctx["headers"])
        assert sub.status_code == 200
        assert sub.get_json()["subscription"]["status"] == "trial"
        gen = client.post("/api/billing/subscription/invoices/generate", headers=ctx["headers"], json={})
        assert gen.status_code == 201, gen.get_json()
        inv = gen.get_json()["invoice"]
        assert inv["units_billed"] >= 1
        assert Decimal(inv["amount_due"]) == Decimal(inv["units_billed"] * 50)
        # M7: typed reference alone no longer activates — a verified
        # Daraja callback must exist first (claim), or the audited
        # manual reconciliation path must be used.
        unverified = client.post(f"/api/billing/subscription/invoices/{inv['id']}/pay",
                                 headers=ctx["headers"], json={"reference": "QKSUB1"})
        assert unverified.status_code == 409
        assert "not verified" in unverified.get_json()["error"]
        paid = client.post(f"/api/billing/subscription/invoices/{inv['id']}/reconcile",
                           headers=ctx["headers"], json={"amount": inv["amount_due"], "reference": f"QKSUB1-{uuid.uuid4().hex[:8]}", "note": "pilot manual"})
        assert paid.status_code == 200
        assert paid.get_json()["subscription"]["status"] == "active"
        assert paid.get_json()["invoice"]["payment_verified"] is False

    # Expired past-due beyond grace blocks landlord endpoints
    with app.app_context():
        sub_rec = Subscription.query.filter_by(landlord_id=ctx["landlord_id"]).one()
        sub_rec.status = "past_due"
        sub_rec.current_period_end = datetime.now(timezone.utc) - timedelta(days=30)
        db.session.commit()
    with app.test_client() as client:
        blocked = client.get("/api/properties", headers=ctx["headers"])
        assert blocked.status_code == 403
