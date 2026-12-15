"""Phase 1: auth security (refresh/revocation/reset/rate-limit), messaging, headers."""
import uuid
from datetime import date, timedelta

import pytest

import auth as auth_module
from extensions import db
from models import Charge, Invoice, Lease, MessageLog, Property, Tenant, Unit, User
from test_config import create_test_app


@pytest.fixture
def app():
    return create_test_app()


def make_landlord():
    user = User(
        full_name="Phase1 Landlord",
        email=f"phase1.{uuid.uuid4().hex}@example.com",
        role="landlord",
    )
    user.set_password("SecurePassword123!")
    db.session.add(user)
    db.session.commit()
    return user


def login(client, user_email, password="SecurePassword123!"):
    return client.post("/api/auth/login", json={"email": user_email, "password": password})


@pytest.fixture
def landlord_and_tokens(app):
    with app.app_context():
        user = make_landlord()
        email = user.email
    with app.test_client() as client:
        resp = login(client, email)
        assert resp.status_code == 200
        tokens = resp.get_json()
    return email, tokens


def test_login_returns_refresh_and_refresh_rotates(app, landlord_and_tokens):
    _, tokens = landlord_and_tokens
    assert tokens["access_token"] and tokens["refresh_token"]
    with app.test_client() as client:
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
        assert me.status_code == 200
        refreshed = client.post(
            "/api/auth/refresh",
            headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
        )
        assert refreshed.status_code == 200
        new_access = refreshed.get_json()["access_token"]
        me2 = client.get("/api/auth/me", headers={"Authorization": f"Bearer {new_access}"})
        assert me2.status_code == 200


def test_logout_revokes_access_and_refresh(app, landlord_and_tokens):
    _, tokens = landlord_and_tokens
    with app.test_client() as client:
        out = client.post(
            "/api/auth/logout",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        assert out.status_code == 200
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
        assert me.status_code == 401
        refreshed = client.post(
            "/api/auth/refresh",
            headers={"Authorization": f"Bearer {tokens['refresh_token']}"},
        )
        assert refreshed.status_code == 401


def test_login_rate_limited(app):
    with app.app_context():
        user = make_landlord()
        email = user.email
    with app.test_client() as client:
        statuses = [login(client, email, "WrongPassword123!").status_code for _ in range(12)]
    assert 429 in statuses
    assert statuses[-1] == 429


def test_password_reset_flow_revokes_old_tokens(app, landlord_and_tokens, monkeypatch):
    email, tokens = landlord_and_tokens
    captured = {}
    monkeypatch.setattr(
        auth_module, "send_password_reset_email",
        lambda user, raw: captured.update(token=raw) or True,
    )
    with app.test_client() as client:
        resp = client.post("/api/auth/password-reset/request", json={"email": email})
        assert resp.status_code == 200
        assert "token" in captured
        confirm = client.post(
            "/api/auth/password-reset/confirm",
            json={"token": captured["token"], "password": "NewSecurePassword456!"},
        )
        assert confirm.status_code == 200
        # Old tokens revoked
        me = client.get("/api/auth/me", headers={"Authorization": f"Bearer {tokens['access_token']}"})
        assert me.status_code == 401
        # Token single-use
        reuse = client.post(
            "/api/auth/password-reset/confirm",
            json={"token": captured["token"], "password": "AnotherSecure789!"},
        )
        assert reuse.status_code == 400
        # New password works
        assert login(client, email, "NewSecurePassword456!").status_code == 200


def test_password_reset_request_is_generic_for_unknown_email(app):
    with app.test_client() as client:
        resp = client.post(
            "/api/auth/password-reset/request",
            json={"email": f"nobody.{uuid.uuid4().hex}@example.com"},
        )
    assert resp.status_code == 200


def make_tenant(app, landlord_id, *, phone="254700000000", whatsapp=True, opt_out=False):
    tenant = Tenant(
        owner_id=landlord_id, full_name="Phase1 Tenant",
        email=f"tenant.{uuid.uuid4().hex}@example.com",
        phone_number=phone, whatsapp_enabled=whatsapp, messaging_opt_out=opt_out,
    )
    db.session.add(tenant)
    db.session.commit()
    return tenant


def test_messaging_whatsapp_first_optout_and_arrears(app, landlord_and_tokens):
    email, tokens = landlord_and_tokens
    headers = {"Authorization": f"Bearer {tokens['access_token']}"}
    with app.app_context():
        landlord = User.query.filter_by(email=email).one()
        tenant = make_tenant(app, landlord.id)
        opted = make_tenant(app, landlord.id, opt_out=True)
        # Overdue issued invoice for arrears-reminders on `tenant`
        prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
        db.session.add(prop)
        db.session.flush()
        unit = Unit(property_id=prop.id, unit_number="B2", bedrooms=1, monthly_rent="10000.00")
        db.session.add(unit)
        db.session.flush()
        lease = Lease(unit_id=unit.id, tenant_id=tenant.id,
                      start_date=date.today() - timedelta(days=60), monthly_rent="10000.00", is_active=True)
        db.session.add(lease)
        db.session.flush()
        inv = Invoice(lease_id=lease.id, period_start=date.today() - timedelta(days=30),
                      period_end=date.today() - timedelta(days=1), due_date=date.today() - timedelta(days=5),
                      purpose="rent", status="issued")
        db.session.add(inv)
        db.session.flush()
        db.session.add(Charge(invoice_id=inv.id, category="rent", description="Rent", amount="10000.00"))
        db.session.commit()
        tenant_id, opted_id = tenant.id, opted.id

    with app.test_client() as client:
        r = client.post(f"/api/messaging/reminders/{tenant_id}", headers=headers,
                        json={"template": "overdue", "amount": "10000.00", "due_date": "2026-12-01"})
        assert r.status_code == 201, r.get_json()
        msg = r.get_json()["message"]
        assert msg["channel"] == "whatsapp" and msg["status"] == "queued"  # null provider

        r2 = client.post(f"/api/messaging/reminders/{opted_id}", headers=headers,
                         json={"template": "rent_due", "amount": "10000.00"})
        assert r2.get_json()["message"]["status"] == "skipped"

        r3 = client.post("/api/messaging/arrears-reminders", headers=headers)
        assert r3.status_code == 201
        # Shared 7-day cadence: the direct 'overdue' reminder above anchors
        # this tenant's cycle today, so the bulk endpoint sends nothing new.
        assert r3.get_json()["count"] == 0

        logs = client.get("/api/messaging/logs", headers=headers)
        assert logs.status_code == 200 and logs.get_json()["count"] >= 2


def test_security_headers_and_db_health_gating(app):
    with app.test_client() as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        assert health.headers.get("X-Content-Type-Options") == "nosniff"
        assert "default-src 'self'" in health.headers.get("Content-Security-Policy", "")
        db_health = client.get("/api/db-health")
        assert db_health.status_code == 401
