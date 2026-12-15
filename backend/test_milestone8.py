"""M8: boot-time configuration guards."""
import pytest

from app import create_app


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
