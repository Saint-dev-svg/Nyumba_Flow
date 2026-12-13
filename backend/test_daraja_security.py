"""Milestone A: Daraja C2B callback verification security regressions.

No real credentials: documentation-range IPs (RFC 5737) and a dummy
secret value used only as an opaque comparison string in tests.
"""
import uuid
from datetime import date, timedelta

import pytest

from app import create_app
from extensions import db
from models import (
    Charge, Invoice, Lease, MpesaCallbackTransaction, Payment, Property,
    PropertyPayBillConfiguration, Tenant, Unit, User,
)
from test_config import create_test_app
from test_mpesa import callback_payload

DARAJA_IP = "203.0.113.10"      # RFC 5737 TEST-NET-3 (stand-in for Safaricom source)
OTHER_IP = "198.51.100.7"       # RFC 5737 TEST-NET-2
PROXY_IP = "127.0.0.1"          # test client default peer (stand-in for trusted nginx)
SECRET = "test-only-shared-secret-value"


@pytest.fixture
def app():
    test_app = create_test_app()
    # Verification is ON in these tests regardless of test_config defaults.
    test_app.config["MPESA_ALLOW_UNVERIFIED_CALLBACKS"] = False
    test_app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = ""
    test_app.config["DARAJA_CALLBACK_SHARED_SECRET"] = ""
    test_app.config["DARAJA_TRUSTED_PROXY_IPS"] = ""
    return test_app


@pytest.fixture
def channel(app):
    with app.app_context():
        landlord = User(full_name="Sec Landlord", email=f"sec.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.flush()
        prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
        db.session.add(prop)
        db.session.flush()
        unit = Unit(property_id=prop.id, unit_number="A1", bedrooms=1, monthly_rent="15000.00", is_active=True)
        tenant = Tenant(owner_id=landlord.id, full_name="T", email=f"t.{uuid.uuid4().hex}@example.com")
        db.session.add_all([unit, tenant])
        db.session.flush()
        lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date.today() - timedelta(days=30),
                      monthly_rent="15000.00", is_active=True)
        conf = PropertyPayBillConfiguration(
            property_id=prop.id, business_shortcode=str(600000 + uuid.uuid4().int % 899999),
            account_reference_type="unit_number", is_active=True)
        db.session.add_all([lease, conf])
        db.session.flush()
        inv = Invoice(lease_id=lease.id, period_start=date(2026, 11, 1), period_end=date(2026, 11, 30),
                      due_date=date(2026, 11, 5), purpose="rent", status="issued")
        db.session.add(inv)
        db.session.flush()
        db.session.add(Charge(invoice_id=inv.id, category="rent", description="Rent", amount="15000.00"))
        db.session.commit()
        yield {"conf": conf.id, "shortcode": conf.business_shortcode, "tenant": tenant.id}


def post_confirmation(app, channel, *, txn, remote_addr=OTHER_IP, headers=None, **payload_kw):
    with app.test_client() as client:
        return client.post(
            f"/api/integrations/daraja/c2b/{channel['conf']}/confirmation",
            json=callback_payload(transaction_id=txn, shortcode=channel["shortcode"], **payload_kw),
            headers=headers or {},
            environ_overrides={"REMOTE_ADDR": remote_addr},
        )


def post_validation(app, channel, *, remote_addr=OTHER_IP, headers=None, conf_id=None):
    with app.test_client() as client:
        return client.post(
            f"/api/integrations/daraja/c2b/{conf_id or channel['conf']}/validation",
            json={}, headers=headers or {},
            environ_overrides={"REMOTE_ADDR": remote_addr},
        )


def unique_txn(prefix):
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


# --- IP allowlist basics ---------------------------------------------------

def test_allowlisted_remote_address_accepted(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    resp = post_confirmation(app, channel, txn=unique_txn("QK-ALLOW"), remote_addr=DARAJA_IP)
    assert resp.status_code == 200


def test_non_allowlisted_remote_address_rejected(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    txn = unique_txn("QK-DENY")
    resp = post_confirmation(app, channel, txn=txn, remote_addr=OTHER_IP)
    assert resp.status_code == 403
    with app.app_context():
        assert MpesaCallbackTransaction.query.filter_by(provider_transaction_id=txn).count() == 0


def test_spoofed_forwarded_for_from_untrusted_peer_rejected(app, channel):
    # No trusted proxies configured: XFF must be ignored entirely.
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    resp = post_confirmation(
        app, channel, txn=unique_txn("QK-SPOOF"), remote_addr=OTHER_IP,
        headers={"X-Forwarded-For": DARAJA_IP},
    )
    assert resp.status_code == 403


def test_forwarded_address_from_trusted_proxy_accepted(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    app.config["DARAJA_TRUSTED_PROXY_IPS"] = PROXY_IP
    resp = post_confirmation(
        app, channel, txn=unique_txn("QK-PROXY"), remote_addr=PROXY_IP,
        headers={"X-Forwarded-For": DARAJA_IP},
    )
    assert resp.status_code == 200


def test_malformed_forwarded_address_fails_closed(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    app.config["DARAJA_TRUSTED_PROXY_IPS"] = PROXY_IP
    resp = post_confirmation(
        app, channel, txn=unique_txn("QK-MALFORMED"), remote_addr=PROXY_IP,
        headers={"X-Forwarded-For": "not-an-ip"},
    )
    assert resp.status_code == 403


def test_multiple_hops_use_last_forwarded_address(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    app.config["DARAJA_TRUSTED_PROXY_IPS"] = PROXY_IP
    # nginx appends the real client: claimed first hop is ignored...
    denied = post_confirmation(
        app, channel, txn=unique_txn("QK-HOPS1"), remote_addr=PROXY_IP,
        headers={"X-Forwarded-For": f"{DARAJA_IP}, {OTHER_IP}"},
    )
    assert denied.status_code == 403
    # ...and an allowlisted LAST hop (real client) is accepted.
    allowed = post_confirmation(
        app, channel, txn=unique_txn("QK-HOPS2"), remote_addr=PROXY_IP,
        headers={"X-Forwarded-For": f"{OTHER_IP}, {DARAJA_IP}"},
    )
    assert allowed.status_code == 200


# --- Shared secret / factor combinations -----------------------------------

def test_shared_secret_success_and_failure(app, channel):
    app.config["DARAJA_CALLBACK_SHARED_SECRET"] = SECRET
    ok = post_confirmation(
        app, channel, txn=unique_txn("QK-SECRET-OK"), remote_addr=OTHER_IP,
        headers={"X-Daraja-Callback-Secret": SECRET},
    )
    assert ok.status_code == 200
    bad = post_confirmation(
        app, channel, txn=unique_txn("QK-SECRET-BAD"), remote_addr=OTHER_IP,
        headers={"X-Daraja-Callback-Secret": "wrong"},
    )
    assert bad.status_code == 403


def test_both_factors_one_failing_rejected(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    app.config["DARAJA_CALLBACK_SHARED_SECRET"] = SECRET
    # IP passes, secret fails -> rejected (AND semantics)
    ip_only = post_confirmation(app, channel, txn=unique_txn("QK-BOTH1"), remote_addr=DARAJA_IP)
    assert ip_only.status_code == 403
    # Secret passes, IP fails -> rejected
    secret_only = post_confirmation(
        app, channel, txn=unique_txn("QK-BOTH2"), remote_addr=OTHER_IP,
        headers={"X-Daraja-Callback-Secret": SECRET},
    )
    assert secret_only.status_code == 403
    # Both pass -> accepted
    both = post_confirmation(
        app, channel, txn=unique_txn("QK-BOTH3"), remote_addr=DARAJA_IP,
        headers={"X-Daraja-Callback-Secret": SECRET},
    )
    assert both.status_code == 200


def test_neither_factor_configured_fails_closed(app, channel):
    # app fixture: no allowlist, no secret, ALLOW_UNVERIFIED=False
    resp = post_confirmation(app, channel, txn=unique_txn("QK-NONE"), remote_addr=DARAJA_IP)
    assert resp.status_code == 403


# --- Validation endpoint / enumeration --------------------------------------

def test_validation_callback_rejected_when_unverified(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    resp = post_validation(app, channel, remote_addr=OTHER_IP)
    assert resp.status_code == 403


def test_legitimate_verified_validation_succeeds(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    resp = post_validation(app, channel, remote_addr=DARAJA_IP)
    assert resp.status_code == 200
    assert resp.get_json()["ResultCode"] == 0


def test_unknown_configuration_id_from_unverified_source(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    # Unverified: 403 before any config lookup (no enumeration oracle).
    unverified = post_validation(app, channel, remote_addr=OTHER_IP, conf_id=999999999)
    assert unverified.status_code == 403
    # Verified caller still gets the legacy 404 for unknown configs.
    verified = post_validation(app, channel, remote_addr=DARAJA_IP, conf_id=999999999)
    assert verified.status_code == 404


# --- Startup safety ----------------------------------------------------------

def test_production_startup_rejects_unverified_callbacks():
    with pytest.raises(RuntimeError, match="MPESA_ALLOW_UNVERIFIED_CALLBACKS"):
        create_app({
            "TESTING": False,
            "JWT_SECRET_KEY": "test-secret-long-enough-for-hs256-tests",
            "MPESA_ALLOW_UNVERIFIED_CALLBACKS": True,
        })


def test_testing_startup_allows_unverified_callbacks():
    # Existing test configuration (TESTING=True) must keep working.
    test_app = create_app({
        "TESTING": True,
        "JWT_SECRET_KEY": "test-secret-long-enough-for-hs256-tests",
        "MPESA_ALLOW_UNVERIFIED_CALLBACKS": True,
        "SQLALCHEMY_DATABASE_URI": "postgresql+psycopg://postgres:postgres@localhost:5432/nyumbaflow_test",
    })
    assert test_app.config["MPESA_ALLOW_UNVERIFIED_CALLBACKS"] is True


# --- Sandbox workflow intact --------------------------------------------------

def test_verified_exact_match_still_autoposts(app, channel):
    app.config["DARAJA_CALLBACK_IP_ALLOWLIST"] = DARAJA_IP
    txn = unique_txn("QK-E2E")
    resp = post_confirmation(app, channel, txn=txn, remote_addr=DARAJA_IP)
    assert resp.status_code == 200
    with app.app_context():
        record = MpesaCallbackTransaction.query.filter_by(provider_transaction_id=txn).one()
        assert record.processing_status == "posted" and record.payment_id
        assert Payment.query.filter_by(tenant_id=channel["tenant"]).count() == 1
