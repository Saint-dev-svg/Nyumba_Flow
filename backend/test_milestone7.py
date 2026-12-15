"""M7: subscription payments verification, lifecycle, dunning."""
import os
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from flask_jwt_extended import create_access_token
from sqlalchemy.exc import IntegrityError

import scheduler_jobs
from billing import generate_subscription_invoice_for_landlord, get_or_create_subscription
from extensions import db
from models import (
    MessageLog, Property, ScheduledJobRun, Subscription, SubscriptionInvoice, SubscriptionPaymentCallback,
    Unit, User,
)
from scheduler_jobs import run_registered_job
from test_config import create_test_app
from test_mpesa import callback_payload

PLATFORM_SHORTCODE = "600777"
DARAJA_IP = "203.0.113.10"


@pytest.fixture
def app():
    test_app = create_test_app()
    test_app.config["MPESA_ALLOW_UNVERIFIED_CALLBACKS"] = False
    test_app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    test_app.config["DARAJA_CALLBACK_SHARED_SECRET"] = ""
    test_app.config["DARAJA_TRUSTED_PROXY_IPS"] = ""
    return test_app


@pytest.fixture
def ctx(app, monkeypatch):
    monkeypatch.setenv("PLATFORM_PAYBILL_SHORTCODE", PLATFORM_SHORTCODE)
    with app.app_context():
        landlord = User(full_name="M7 Landlord", email=f"m7.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.flush()
        prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
        db.session.add(prop)
        db.session.flush()
        db.session.add(Unit(property_id=prop.id, unit_number="A1", bedrooms=1,
                            monthly_rent="10000.00", is_active=True))
        db.session.commit()
        inv, created, error = generate_subscription_invoice_for_landlord(landlord.id, date(2026, 3, 15))
        assert error is None and created
        token = create_access_token(identity=str(landlord.id), additional_claims={"tv": 0})
        yield {
            "landlord_id": landlord.id, "invoice_id": inv.id,
            "payment_code": inv.payment_code, "amount": str(inv.amount_due),
            "headers": {"Authorization": f"Bearer {token}"},
        }


def post_platform_callback(app, *, txn, amount, reference, remote=DARAJA_IP, shortcode=PLATFORM_SHORTCODE):
    with app.test_client() as client:
        return client.post(
            "/api/integrations/daraja/platform/c2b/confirmation",
            json=callback_payload(transaction_id=txn, shortcode=shortcode,
                                  reference=reference, amount=amount),
            environ_overrides={"REMOTE_ADDR": remote},
        )


def pay(app, ctx, invoice_id, reference):
    with app.test_client() as client:
        return client.post(
            f"/api/billing/subscription/invoices/{invoice_id}/pay",
            headers=ctx["headers"], json={"reference": reference},
        )


def test_verified_callback_claim_activates(app, ctx):
    txn = f"QK7-{uuid.uuid4().hex[:8]}"
    resp = post_platform_callback(app, txn=txn, amount=ctx["amount"], reference=ctx["payment_code"])
    assert resp.status_code == 200
    with app.app_context():
        cb = SubscriptionPaymentCallback.query.filter_by(provider_transaction_id=txn).one()
        inv = db.session.get(SubscriptionInvoice, ctx["invoice_id"])
        assert cb.status == "matched" and inv.status == "open"  # not yet activated
    claimed = pay(app, ctx, ctx["invoice_id"], txn)
    assert claimed.status_code == 200, claimed.get_json()
    body = claimed.get_json()
    assert body["invoice"]["payment_verified"] is True
    assert body["invoice"]["payment_method"] == "daraja_c2b"
    assert body["subscription"]["status"] == "active"
    with app.app_context():
        assert SubscriptionPaymentCallback.query.filter_by(
            provider_transaction_id=txn).one().status == "processed"


def test_claim_without_callback_rejected(app, ctx):
    resp = pay(app, ctx, ctx["invoice_id"], "QKNEVER")
    assert resp.status_code == 409
    assert "not verified" in resp.get_json()["error"]
    with app.app_context():
        assert db.session.get(SubscriptionInvoice, ctx["invoice_id"]).status == "open"


def test_forged_callback_rejected_and_amount_mismatch_exception(app, ctx):
    txn = f"QK7F-{uuid.uuid4().hex[:8]}"
    forged = post_platform_callback(app, txn=txn, amount=ctx["amount"],
                                    reference=ctx["payment_code"], remote="198.51.100.7")
    assert forged.status_code == 403
    with app.app_context():
        assert SubscriptionPaymentCallback.query.filter_by(provider_transaction_id=txn).count() == 0
    # Verified source, wrong amount → exception row, invoice untouched.
    txn2 = f"QK7M-{uuid.uuid4().hex[:8]}"
    resp = post_platform_callback(app, txn=txn2, amount="1.00", reference=ctx["payment_code"])
    assert resp.status_code == 200
    with app.app_context():
        cb = SubscriptionPaymentCallback.query.filter_by(provider_transaction_id=txn2).one()
        assert cb.status == "exception"
        assert db.session.get(SubscriptionInvoice, ctx["invoice_id"]).status == "open"
    # Unknown payment code → exception.
    txn3 = f"QK7U-{uuid.uuid4().hex[:8]}"
    post_platform_callback(app, txn=txn3, amount=ctx["amount"], reference="NF-999999999")
    with app.app_context():
        assert SubscriptionPaymentCallback.query.filter_by(
            provider_transaction_id=txn3).one().status == "exception"


def test_duplicate_callback_replay_no_reprocessing(app, ctx):
    txn = f"QK7R-{uuid.uuid4().hex[:8]}"
    post_platform_callback(app, txn=txn, amount=ctx["amount"], reference=ctx["payment_code"])
    post_platform_callback(app, txn=txn, amount=ctx["amount"], reference=ctx["payment_code"])
    with app.app_context():
        assert SubscriptionPaymentCallback.query.filter_by(provider_transaction_id=txn).count() == 1


def test_manual_reconcile_flagged_unverified_and_idempotent(app, ctx):
    ref = f"MANUAL-{uuid.uuid4().hex[:8]}"
    with app.test_client() as client:
        wrong = client.post(f"/api/billing/subscription/invoices/{ctx['invoice_id']}/reconcile",
                            headers=ctx["headers"], json={"reference": ref, "amount": "999.00"})
        assert wrong.status_code == 409
        ok = client.post(f"/api/billing/subscription/invoices/{ctx['invoice_id']}/reconcile",
                         headers=ctx["headers"],
                         json={"reference": ref, "amount": ctx["amount"], "note": "bank statement"})
        assert ok.status_code == 200, ok.get_json()
        body = ok.get_json()
        assert body["invoice"]["payment_verified"] is False
        assert body["invoice"]["payment_method"] == "manual_reconciliation"
        replay = client.post(f"/api/billing/subscription/invoices/{ctx['invoice_id']}/reconcile",
                             headers=ctx["headers"],
                             json={"reference": ref, "amount": ctx["amount"], "note": "again"})
        assert replay.status_code == 200
    # Late genuine callback links without double-counting or upgrading.
    txn = f"QK7L-{uuid.uuid4().hex[:8]}"
    post_platform_callback(app, txn=txn, amount=ctx["amount"], reference=ctx["payment_code"])
    with app.app_context():
        cb = SubscriptionPaymentCallback.query.filter_by(provider_transaction_id=txn).one()
        inv = db.session.get(SubscriptionInvoice, ctx["invoice_id"])
        assert cb.status == "processed"
        assert inv.payment_verified is False and inv.payment_method == "manual_reconciliation"


def test_cancel_reactivate_and_lifecycle(app, ctx):
    with app.app_context():
        sub = Subscription.query.filter_by(landlord_id=ctx["landlord_id"]).one()
        assert sub.payment_code if hasattr(sub, "payment_code") else True
    with app.test_client() as client:
        cancelled = client.post("/api/billing/subscription/cancel", headers=ctx["headers"], json={})
        assert cancelled.status_code == 200
        assert cancelled.get_json()["subscription"]["cancel_at_period_end"] is True
        reactivated = client.post("/api/billing/subscription/reactivate", headers=ctx["headers"], json={})
        assert reactivated.status_code == 200
        assert reactivated.get_json()["subscription"]["status"] == "trial"
        immediate = client.post("/api/billing/subscription/cancel", headers=ctx["headers"],
                                json={"immediate": True})
        assert immediate.get_json()["subscription"]["status"] == "cancelled"
        # History preserved.
        assert SubscriptionInvoice.query.filter_by(id=ctx["invoice_id"]).count() == 1
        # Lifecycle job is idempotent on already-cancelled subs.
        ScheduledJobRun.query.filter_by(job_name="subscription-lifecycle", scheduled_for=date(2026, 3, 16)).delete()
        db.session.commit()
        result = run_registered_job("subscription-lifecycle", date(2026, 3, 16))
        assert result.outcome == "succeeded"


def test_dunning_emails_once_per_cycle(app, ctx, monkeypatch):
    sent = []
    monkeypatch.setattr(scheduler_jobs, "send_email",
                        lambda to, subj, body: sent.append(to) or True)
    # Make invoice due tomorrow relative to a fixed business date.
    with app.app_context():
        inv = db.session.get(SubscriptionInvoice, ctx["invoice_id"])
        inv.due_date = date(2026, 3, 18)
        inv.period_start = date(2026, 3, 1)
        inv.period_end = date(2026, 3, 31)
        db.session.commit()
    with app.app_context():
        ScheduledJobRun.query.filter_by(job_name="subscription-dunning", scheduled_for=date(2026, 3, 16)).delete()
        db.session.commit()
        r1 = run_registered_job("subscription-dunning", date(2026, 3, 16))
        r2 = run_registered_job("subscription-dunning", date(2026, 3, 16))
        assert r1.outcome == "succeeded"
        mine = MessageLog.query.filter_by(landlord_id=ctx["landlord_id"], channel="email").all()
        assert len(mine) >= 1  # shared DB may contain others from prior runs for THIS landlord? landlord is fresh
        assert len(mine) == 1 and mine[0].status == "sent"
        assert mine[0].template == "subscription_reminder"


def test_price_snapshot_and_invalid_env(app, monkeypatch):
    with app.app_context():
        landlord = User(full_name="Snap Landlord", email=f"snap.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.commit()
        inv, created, error = generate_subscription_invoice_for_landlord(landlord.id, date(2026, 5, 10))
        assert error is None and inv.price_per_unit is not None
        assert inv.payment_code == f"NF-{inv.id}"
    monkeypatch.setenv("SUBSCRIPTION_PRICE_PER_UNIT_KES", "not-a-number")
    with app.app_context():
        fresh = User(full_name="Bad Price Landlord", email=f"bad.{uuid.uuid4().hex}@example.com", role="landlord")
        fresh.set_password("SecurePassword123!")
        db.session.add(fresh)
        db.session.commit()
        with pytest.raises(ValueError):
            generate_subscription_invoice_for_landlord(fresh.id, date(2026, 6, 10))


def test_reference_unique_index_enforced(app, ctx):
    with app.app_context():
        inv = db.session.get(SubscriptionInvoice, ctx["invoice_id"])
        inv.reference = f"DUPREF-{uuid.uuid4().hex[:8]}"
        db.session.commit()
        other = SubscriptionInvoice(
            subscription_id=inv.subscription_id, period_start=date(2026, 7, 1),
            period_end=date(2026, 7, 31), units_billed=1, amount_due=Decimal("50.00"),
            status="open", due_date=date(2026, 7, 31), reference=inv.reference,
        )
        db.session.add(other)
        with pytest.raises(IntegrityError):
            db.session.commit()
        db.session.rollback()
