"""M8: boot-time configuration guards."""
import uuid

import pytest

from app import create_app
from extensions import db
from models import Property, Tenant, User
from test_config import create_test_app


@pytest.fixture
def app():
    return create_test_app()


def _cfg(**overrides):
    base = {
        "TESTING": False,
        "JWT_SECRET_KEY": "a-real-secret-value-for-boot-tests",
        "SQLALCHEMY_DATABASE_URI": "postgresql+psycopg://postgres:postgres@localhost:5432/nyumbaflow_test",
    }
    base.update(overrides)
    return base


def test_placeholder_jwt_secret_refused(monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "postgres")
    with pytest.raises(RuntimeError, match="change-me"):
        create_app(_cfg(JWT_SECRET_KEY="change-me"))


def test_invalid_daraja_environment_refused_at_boot(monkeypatch):
    monkeypatch.setenv("MPESA_ENVIRONMENT", "staging")
    monkeypatch.setenv("DB_PASSWORD", "postgres")
    with pytest.raises(RuntimeError):
        create_app(_cfg())


def test_production_requires_callback_verification_config(monkeypatch):
    monkeypatch.setenv("MPESA_ENVIRONMENT", "production")
    monkeypatch.setenv("DB_PASSWORD", "postgres")
    monkeypatch.delenv("DARAJA_CALLBACK_IP_ALLOWLIST", raising=False)
    monkeypatch.delenv("DARAJA_CALLBACK_SHARED_SECRET", raising=False)
    with pytest.raises(RuntimeError, match="DARAJA_CALLBACK"):
        create_app(_cfg())


def test_invalid_subscription_price_refused_at_boot(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_PRICE_PER_UNIT_KES", "not-a-number")
    monkeypatch.setenv("DB_PASSWORD", "postgres")
    with pytest.raises(RuntimeError):
        create_app(_cfg())


def test_valid_config_boots(monkeypatch):
    monkeypatch.setenv("MPESA_ENVIRONMENT", "sandbox")
    monkeypatch.setenv("DB_PASSWORD", "postgres")
    monkeypatch.setenv("SUBSCRIPTION_PRICE_PER_UNIT_KES", "75")
    app = create_app(_cfg())
    assert app.config["JWT_SECRET_KEY"]


def test_log_formatter_redacts_secrets():
    import logging
    from app import _RedactingFormatter
    formatter = _RedactingFormatter("%(message)s")
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "Bearer abc123token password=hunter2secret", None, None)
    rendered = formatter.format(record)
    assert "abc123token" not in rendered and "hunter2secret" not in rendered
    assert "[REDACTED]" in rendered


class _FakeRedis:
    def __init__(self):
        self.sets = {}

    def zremrangebyscore(self, key, lo, hi):
        now_scores = self.sets.get(key, {})
        self.sets[key] = {m: s for m, s in now_scores.items() if s > hi}
        return 0

    def zcard(self, key):
        return len(self.sets.get(key, {}))

    def zadd(self, key, mapping):
        self.sets.setdefault(key, {}).update(mapping)
        return len(mapping)

    def expire(self, key, seconds):
        return True


def test_redis_limiter_enforces_limit_and_window():
    from rate_limit import RedisRateLimiter
    limiter = RedisRateLimiter(_FakeRedis())
    assert limiter.allow("k", 2, 60, now=1000.0)
    assert limiter.allow("k", 2, 60, now=1001.0)
    assert not limiter.allow("k", 2, 60, now=1002.0)
    assert limiter.allow("k", 2, 60, now=1061.0)  # window slid past first hit


def test_pagination_envelope_and_bounds(app):
    with app.app_context():
        landlord = User(full_name="Pg Landlord", email=f"pg.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.commit()
        for i in range(5):
            db.session.add(Property(owner_id=landlord.id, name=f"PgProp-{i}-{uuid.uuid4().hex[:6]}", address="Nairobi"))
        db.session.commit()
        headers = _headers(landlord.id)
    with app.test_client() as client:
        page1 = client.get("/api/properties?page=1&per_page=2", headers=headers).get_json()
        page3 = client.get("/api/properties?page=3&per_page=2", headers=headers).get_json()
        clamped = client.get("/api/properties?per_page=9999", headers=headers).get_json()
    assert page1["total"] == 5 and len(page1["properties"]) == 2
    assert page1["page"] == 1 and page1["per_page"] == 2 and page1["count"] == 5
    assert len(page3["properties"]) == 1
    assert clamped["per_page"] == 100


def test_openapi_spec_lists_core_paths(app):
    with app.test_client() as client:
        resp = client.get("/api/openapi.json")
    assert resp.status_code == 200
    paths = resp.get_json()["paths"]
    for expected in ("/api/auth/login", "/api/invoices", "/api/payments",
                     "/api/reports/financial", "/api/reports/occupancy",
                     "/api/integrations/daraja/platform/c2b/confirmation"):
        assert expected in paths, expected


def test_dsar_export_bundle_and_isolation(app):
    with app.app_context():
        landlord = User(full_name="Dsar Landlord", email=f"dsar.{uuid.uuid4().hex}@example.com", role="landlord")
        landlord.set_password("SecurePassword123!")
        db.session.add(landlord)
        db.session.flush()
        tenant = Tenant(owner_id=landlord.id, full_name="Dsar Tenant",
                        email=f"dt.{uuid.uuid4().hex}@example.com", phone_number="254700000099")
        other_landlord = User(full_name="Other Landlord", email=f"dsar2.{uuid.uuid4().hex}@example.com", role="landlord")
        other_landlord.set_password("SecurePassword123!")
        db.session.add_all([tenant, other_landlord])
        db.session.commit()
        headers = _headers(landlord.id)
        other_headers = _headers(other_landlord.id)
        tenant_id = tenant.id
    with app.test_client() as client:
        bundle = client.get(f"/api/tenants/{tenant_id}/export", headers=headers)
        assert bundle.status_code == 200
        body = bundle.get_json()
        assert body["tenant"]["id"] == tenant_id
        assert body["tenant"]["email"] == tenant.email
        assert "leases" in body and "invoices" in body and "payments" in body and "messages" in body
        foreign = client.get(f"/api/tenants/{tenant_id}/export", headers=other_headers)
        assert foreign.status_code == 404


def _headers(user_id):
    from flask_jwt_extended import create_access_token
    token = create_access_token(identity=str(user_id), additional_claims={"tv": 0})
    return {"Authorization": f"Bearer {token}"}
