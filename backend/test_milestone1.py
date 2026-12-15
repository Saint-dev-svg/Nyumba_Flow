"""Milestone 1: correctness/isolation fixes (payments, Daraja races, voids, subscription)."""
import threading
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest
from flask_jwt_extended import create_access_token

from extensions import db
from models import (
    Charge, Invoice, Lease, MpesaCallbackTransaction, Payment, PaymentAllocation,
    Property, Subscription, SubscriptionInvoice, Tenant, Unit, User,
)
from test_config import create_test_app
from test_mpesa import callback_payload


@pytest.fixture
def app():
    return create_test_app()


def make_landlord():
    u = User(full_name="M1 Landlord", email=f"m1.{uuid.uuid4().hex}@example.com", role="landlord")
    u.set_password("SecurePassword123!")
    db.session.add(u)
    db.session.commit()
    return u


def make_setup(landlord, rent="15000.00", *, invoice_amount=None, due_days_ago=5):
    prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
    db.session.add(prop)
    db.session.flush()
    unit = Unit(property_id=prop.id, unit_number=f"A{uuid.uuid4().hex[:4]}", bedrooms=1,
                monthly_rent=rent, is_active=True)
    tenant = Tenant(owner_id=landlord.id, full_name="M1 Tenant",
                    email=f"t.{uuid.uuid4().hex}@example.com", phone_number="254700000005")
    db.session.add_all([unit, tenant])
    db.session.flush()
    lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date.today() - timedelta(days=90),
                  monthly_rent=rent, is_active=True)
    db.session.add(lease)
    db.session.flush()
    inv = Invoice(lease_id=lease.id, period_start=date(2026, 11, 1), period_end=date(2026, 11, 30),
                  due_date=date.today() - timedelta(days=due_days_ago), purpose="rent", status="issued")
    db.session.add(inv)
    db.session.flush()
    charge = Charge(invoice_id=inv.id, category="rent", description="Rent",
                    amount=invoice_amount or rent)
    db.session.add(charge)
    db.session.commit()
    return prop, unit, tenant, lease, inv, charge


def headers_for(user_id, tv=0):
    token = create_access_token(identity=str(user_id), additional_claims={"tv": tv})
    return {"Authorization": f"Bearer {token}"}


def make_paybill(landlord, prop, shortcode=None):
    from models import PropertyPayBillConfiguration
    conf = PropertyPayBillConfiguration(
        property_id=prop.id,
        business_shortcode=shortcode or str(600000 + uuid.uuid4().int % 899999),
        account_reference_type="unit_number", is_active=True)
    db.session.add(conf)
    db.session.commit()
    return conf


# --- M1a maintenance ownership ------------------------------------------------

def test_maintenance_rejects_foreign_unit_and_tenant(app):
    with app.app_context():
        landlord_a = make_landlord()
        landlord_b = make_landlord()
        prop_a, unit_a, tenant_a, *_ = make_setup(landlord_a)
        _prop_b, unit_b, tenant_b, *_ = make_setup(landlord_b)
        headers = headers_for(landlord_a.id)
        with app.test_client() as client:
            foreign_unit = client.post("/api/operations/maintenance", headers=headers, json={
                "property_id": prop_a.id, "unit_id": unit_b.id, "title": "x"})
            assert foreign_unit.status_code == 400
            foreign_tenant = client.post("/api/operations/maintenance", headers=headers, json={
                "property_id": prop_a.id, "tenant_id": tenant_b.id, "title": "x"})
            assert foreign_tenant.status_code == 404
            ok = client.post("/api/operations/maintenance", headers=headers, json={
                "property_id": prop_a.id, "unit_id": unit_a.id, "tenant_id": tenant_a.id, "title": "ok"})
            assert ok.status_code == 201


# --- M1b manual payment dedupe --------------------------------------------------

def test_manual_payment_idempotency_and_reference_dedupe(app):
    with app.app_context():
        landlord = make_landlord()
        _p, _u, tenant, *_ = make_setup(landlord)
        headers = headers_for(landlord.id)
        payload = {"tenant_id": tenant.id, "amount": "5000.00", "method": "M-pesa", "reference": "QKMANUAL1"}
        with app.test_client() as client:
            first = client.post("/api/payments", headers={**headers, "Idempotency-Key": "pay-key-1"}, json=payload)
            assert first.status_code == 201
            replay = client.post("/api/payments", headers={**headers, "Idempotency-Key": "pay-key-1"}, json=payload)
            assert replay.status_code == 200
            assert replay.get_json()["payment"]["id"] == first.get_json()["payment"]["id"]
            # A manual entry reusing a Daraja-posted TransID returns that
            # payment instead of double-counting (free-form manual
            # references are unaffected — see payments.record_payment).
            daraja_txn = f"QKDARAJA{uuid.uuid4().hex[:6]}"
            db.session.add(Payment(
                tenant_id=tenant.id, amount="7000.00", currency="KES", method="M-pesa",
                reference=daraja_txn, idempotency_key=f"mpesa:{daraja_txn}"))
            db.session.commit()
            by_ref = client.post("/api/payments", headers=headers, json={
                "tenant_id": tenant.id, "amount": "7000.00", "method": "M-pesa", "reference": daraja_txn})
            assert by_ref.status_code == 200
            assert by_ref.get_json()["payment"]["reference"] == daraja_txn
            assert Payment.query.filter_by(tenant_id=tenant.id).count() == 2


# --- M1c Daraja races + exception recovery --------------------------------------

def post_callback(app, conf, txn, amount, reference):
    with app.test_client() as client:
        return client.post(
            f"/api/integrations/daraja/c2b/{conf.id}/confirmation",
            json=callback_payload(transaction_id=txn, shortcode=conf.business_shortcode,
                                  reference=reference, amount=amount),
        )


def test_concurrent_exact_callbacks_do_not_overallocate(app):
    with app.app_context():
        landlord = make_landlord()
        _p, unit, _t, lease, _inv, charge = make_setup(landlord, rent="15000.00")
        conf = make_paybill(landlord, _p)
        unit_number = unit.unit_number
        barrier = threading.Barrier(2)
        results = {}

        def deliver(name, txn):
            barrier.wait(timeout=10)
            with app.app_context():
                with app.test_client() as client:
                    resp = client.post(
                        f"/api/integrations/daraja/c2b/{conf.id}/confirmation",
                        json=callback_payload(transaction_id=txn, shortcode=conf.business_shortcode,
                                              reference=unit_number, amount="15000.00"),
                    )
                    results[name] = resp.status_code

        threads = [threading.Thread(target=deliver, args=(n, f"QK-RACE-{n}-{uuid.uuid4().hex[:6]}")) for n in ("a", "b")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)
        assert results == {"a": 200, "b": 200}
        txns = MpesaCallbackTransaction.query.filter_by(paybill_configuration_id=conf.id).all()
        assert len(txns) == 2
        assert sorted(t.processing_status for t in txns) == ["posted", "review"]
        total_allocated = sum(
            (Decimal(a.amount) for a in PaymentAllocation.query.join(Charge).filter(Charge.id == charge.id)),
            Decimal("0.00"),
        )
        assert total_allocated == Decimal("15000.00")


def test_exception_transaction_assign_then_allocate(app):
    with app.app_context():
        landlord = make_landlord()
        _p, _unit, _tenant, lease, _inv, charge = make_setup(landlord)
        conf = make_paybill(landlord, _p)
        headers = headers_for(landlord.id)
        txn = f"QK-EXC-{uuid.uuid4().hex[:8]}"
        # Mistyped unit reference → exception (no lease attached).
        resp = post_callback(app, conf, txn, "15000.00", "NO-SUCH-UNIT")
        assert resp.status_code == 200
        record = MpesaCallbackTransaction.query.filter_by(provider_transaction_id=txn).one()
        assert record.processing_status == "exception" and record.lease_id is None
        with app.test_client() as client:
            assigned = client.post(f"/api/mpesa/transactions/{record.id}/assign",
                                   headers=headers, json={"lease_id": lease.id})
            assert assigned.status_code == 200, assigned.get_json()
            assert assigned.get_json()["transaction"]["processing_status"] == "review"
            allocated = client.post(
                f"/api/mpesa/transactions/{record.id}/allocate",
                headers={**headers, "Idempotency-Key": "assign-alloc-1"},
                json={"allocations": [{"charge_id": charge.id, "amount": "15000.00"}]},
            )
            assert allocated.status_code == 200, allocated.get_json()
            # Idempotent replay returns the outcome, not 409.
            replay = client.post(
                f"/api/mpesa/transactions/{record.id}/allocate",
                headers={**headers, "Idempotency-Key": "assign-alloc-1"},
                json={"allocations": [{"charge_id": charge.id, "amount": "15000.00"}]},
            )
            assert replay.status_code == 200
        assert Payment.query.filter_by(reference=txn).count() == 1


# --- M1e invoice void / issue guard ------------------------------------------------

def test_invoice_void_and_issue_ended_lease_guard(app):
    with app.app_context():
        landlord = make_landlord()
        _p, _u, tenant, lease, inv, charge = make_setup(landlord)
        headers = headers_for(landlord.id)
        with app.test_client() as client:
            # Draft for ended lease cannot be issued.
            lease.is_active = False
            db.session.commit()
            blocked = client.post(f"/api/invoices/{inv.id}/issue", headers=headers)
            assert blocked.status_code == 409
            # Voiding an issued unpaid invoice works.
            voided = client.post(f"/api/invoices/{inv.id}/void", headers=headers)
            assert voided.status_code == 200 and voided.get_json()["invoice"]["status"] == "void"
            again = client.post(f"/api/invoices/{inv.id}/void", headers=headers)
            assert again.status_code == 409


# --- M1f subscription hardening ------------------------------------------------------

def test_registration_creates_trial_subscription(app):
    email = f"trial.{uuid.uuid4().hex}@example.com"
    with app.test_client() as client:
        resp = client.post("/api/auth/register", json={
            "full_name": "Trial Landlord", "email": email, "password": "SecurePassword123!"})
        assert resp.status_code == 201
        user_id = resp.get_json()["user"]["id"]
        headers = {"Authorization": f"Bearer {resp.get_json()['access_token']}"}
        sub = client.get("/api/billing/subscription", headers=headers)
        assert sub.get_json()["subscription"]["status"] == "trial"


def test_subscription_void_pay_and_duplicate_reference_rejected(app):
    with app.app_context():
        landlord = make_landlord()
        prop, unit, *_ = make_setup(landlord)
        from billing import get_or_create_subscription
        sub = get_or_create_subscription(landlord.id)
        void_inv = SubscriptionInvoice(
            subscription_id=sub.id, period_start=date(2026, 4, 1), period_end=date(2026, 4, 30),
            units_billed=1, amount_due=Decimal("50.00"), status="void", due_date=date(2026, 4, 30))
        open_inv = SubscriptionInvoice(
            subscription_id=sub.id, period_start=date(2026, 5, 1), period_end=date(2026, 5, 31),
            units_billed=1, amount_due=Decimal("50.00"), status="open", due_date=date(2026, 5, 31))
        db.session.add_all([void_inv, open_inv])
        db.session.commit()
        headers = headers_for(landlord.id)
        with app.test_client() as client:
            bad = client.post(f"/api/billing/subscription/invoices/{void_inv.id}/pay",
                              headers=headers, json={"amount": "50.00", "reference": "QKVOID1"})
            assert bad.status_code == 409
            # M7: typed reference alone cannot activate (no verified callback).
            unverified = client.post(f"/api/billing/subscription/invoices/{open_inv.id}/pay",
                                     headers=headers, json={"reference": "QKOPEN1"})
            assert unverified.status_code == 409
            ref = f"QKOPEN1-{uuid.uuid4().hex[:8]}"
            ok = client.post(f"/api/billing/subscription/invoices/{open_inv.id}/reconcile",
                             headers=headers, json={"amount": "50.00", "reference": ref})
            assert ok.status_code == 200
            # Second invoice reusing the reference is refused (create another open one).
            third = SubscriptionInvoice(
                subscription_id=sub.id, period_start=date(2026, 6, 1), period_end=date(2026, 6, 30),
                units_billed=1, amount_due=Decimal("50.00"), status="open", due_date=date(2026, 6, 30))
            db.session.add(third)
            db.session.commit()
            dup = client.post(f"/api/billing/subscription/invoices/{third.id}/reconcile",
                              headers=headers, json={"amount": "50.00", "reference": ref})
            assert dup.status_code == 409
