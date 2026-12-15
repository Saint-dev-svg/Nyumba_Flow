import logging
import os
import re
import sys
import uuid
from datetime import timedelta

from extensions import db
from dotenv import load_dotenv
from flask import Flask, jsonify
from flask_migrate import Migrate
from sqlalchemy import text
from sqlalchemy.engine import URL
from flask_jwt_extended import JWTManager
from auth import auth_bp
from invoices import invoices_bp
from leases import leases_bp
from payments import payments_bp
from mpesa import mpesa_bp
from properties import properties_bp
from reports import reports_bp
from tenants import tenants_bp
from units import units_bp
from billing_settings import billing_settings_bp
from billing import billing_bp
from messaging import messaging_bp
from operations import operations_bp
from platform_callbacks import platform_callbacks_bp
from tenant_portal import tenant_portal_bp
from utility_billing import utility_billing_bp


_REDACT_PATTERNS = [
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]+"), "Bearer [REDACTED]"),
    (re.compile(r"(?i)(password|secret|token|api[_-]?key)(\s*[:=]\s*)\S+"), r"\1\2[REDACTED]"),
]


class _RedactingFormatter(logging.Formatter):
    def format(self, record):
        text = super().format(record)
        for pattern, repl in _REDACT_PATTERNS:
            text = pattern.sub(repl, text)
        return text


class _RequestIdFilter(logging.Filter):
    def filter(self, record):
        try:
            from flask import g, has_app_context
            record.request_id = getattr(g, "request_id", "-") if has_app_context() else "-"
        except Exception:
            record.request_id = "-"
        return True


def _configure_logging(app):
    level_name = (os.getenv("LOG_LEVEL") or "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(_RedactingFormatter(
        "%(asctime)s level=%(levelname)s logger=%(name)s rid=%(request_id)s %(message)s"
    ))
    handler.addFilter(_RequestIdFilter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level)
    app.logger.setLevel(level)

    @app.before_request
    def _assign_request_id():
        from flask import g, request
        incoming = (request.headers.get("X-Request-Id") or "").strip()
        g.request_id = incoming[:64] if incoming and all(c.isalnum() or c in "-_" for c in incoming) else uuid.uuid4().hex[:16]

    @app.after_request
    def _echo_request_id(response):
        from flask import g
        if getattr(g, "request_id", None):
            response.headers.setdefault("X-Request-Id", g.request_id)
        return response


load_dotenv()


def create_app(test_config=None):
    app = Flask(__name__)

    database_url = URL.create(
        drivername="postgresql+psycopg",
        username=os.getenv("DB_USER"),
        password=os.getenv("DB_PASSWORD"),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5432")),
        database=os.getenv("DB_NAME", "nyumbaflow"),
    )

    app.config["SQLALCHEMY_DATABASE_URI"] = database_url
    app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
    app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024  # 1 MiB request cap (M8)
    app.config["JWT_SECRET_KEY"] = os.getenv("JWT_SECRET_KEY")
    app.config["JWT_ACCESS_TOKEN_EXPIRES"] = 3600
    app.config["JWT_REFRESH_TOKEN_EXPIRES"] = timedelta(days=30)
    app.config.setdefault("MPESA_ALLOW_UNVERIFIED_CALLBACKS", os.getenv("MPESA_ALLOW_UNVERIFIED_CALLBACKS", "").lower() in {"1", "true", "yes"})
    app.config.setdefault("DARAJA_CALLBACK_IP_ALLOWLIST", os.getenv("DARAJA_CALLBACK_IP_ALLOWLIST", ""))
    app.config.setdefault("DARAJA_CALLBACK_SHARED_SECRET", os.getenv("DARAJA_CALLBACK_SHARED_SECRET", ""))
    app.config.setdefault("DARAJA_TRUSTED_PROXY_IPS", os.getenv("DARAJA_TRUSTED_PROXY_IPS", ""))
    # CORS only for deployed frontend origin(s); unset = no cross-origin allowed
    cors_origins = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
    if cors_origins:
        try:
            from flask_cors import CORS
            CORS(app, resources={r"/api/*": {"origins": cors_origins}})
        except ImportError:
            pass
    @app.after_request
    def _security_headers(resp):
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "no-referrer")
        resp.headers.setdefault("Content-Security-Policy", "default-src 'self'")
        return resp

    # Allow explicit test configuration (especially the test database URI) to
    # override environment-backed defaults.
    if test_config:
        app.config.update(test_config)

    if not app.config.get("JWT_SECRET_KEY"):
        raise RuntimeError("JWT_SECRET_KEY must be set in the environment or app config.")

    # M8 Stage 2 fail-fast: placeholder secrets + invalid Daraja/
    # pricing config must not boot silently outside testing.
    if not app.config.get("TESTING"):
        for _key in ("JWT_SECRET_KEY",):
            if str(app.config.get(_key) or "").strip() == "change-me":
                raise RuntimeError(f"{_key} must be set to a real secret (placeholder 'change-me' refused).")
        if (os.getenv("DB_PASSWORD") or "").strip() == "change-me":
            raise RuntimeError("DB_PASSWORD must be set to a real secret (placeholder 'change-me' refused).")
        if (os.getenv("DB_USER") or "") == "postgres" and not os.getenv("DB_PASSWORD"):
            raise RuntimeError("DB_PASSWORD must be set.")
        from mpesa_oauth import daraja_environment
        _env = daraja_environment()  # raises on invalid MPESA_ENVIRONMENT
        if _env == "production" and not (
            app.config.get("DARAJA_CALLBACK_IP_ALLOWLIST") or app.config.get("DARAJA_CALLBACK_SHARED_SECRET")
        ):
            raise RuntimeError(
                "Production Daraja requires DARAJA_CALLBACK_IP_ALLOWLIST and/or "
                "DARAJA_CALLBACK_SHARED_SECRET to be configured."
            )
        from billing import _validate_price_config
        try:
            _validate_price_config()
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc

    # Fail closed: unverified Daraja callbacks must never be enabled
    # outside testing (test_config sets TESTING=True explicitly).
    if app.config.get("MPESA_ALLOW_UNVERIFIED_CALLBACKS") and not app.config.get("TESTING"):
        raise RuntimeError(
            "MPESA_ALLOW_UNVERIFIED_CALLBACKS must not be enabled outside testing; "
            "configure DARAJA_CALLBACK_IP_ALLOWLIST and/or DARAJA_CALLBACK_SHARED_SECRET instead."
        )

    _configure_logging(app)
    db.init_app(app)
    jwt = JWTManager(app)
    Migrate(app, db)
    app.register_blueprint(auth_bp)
    app.register_blueprint(invoices_bp)
    app.register_blueprint(leases_bp)
    app.register_blueprint(payments_bp)
    app.register_blueprint(mpesa_bp)
    app.register_blueprint(properties_bp)
    app.register_blueprint(reports_bp)
    app.register_blueprint(tenants_bp)
    app.register_blueprint(units_bp)
    app.register_blueprint(utility_billing_bp)
    app.register_blueprint(billing_settings_bp)
    app.register_blueprint(messaging_bp)
    app.register_blueprint(tenant_portal_bp)
    app.register_blueprint(operations_bp)
    app.register_blueprint(billing_bp)
    app.register_blueprint(platform_callbacks_bp)
    @app.get("/api/health")
    def health_check():
        return jsonify({
            "status": "ok",
            "application": "NyumbaFlow API"
        })

    @app.get("/api/db-health")
    def database_health_check():
        # Gated: unauthenticated detail leaks infra status (plan 6.2). Requires secret header or JWT.
        from flask import request as _req
        from flask_jwt_extended import verify_jwt_in_request
        if _req.headers.get("X-Health-Secret") != os.getenv("HEALTH_CHECK_SECRET") or not os.getenv("HEALTH_CHECK_SECRET"):
            try:
                verify_jwt_in_request(optional=True)
                from flask_jwt_extended import get_jwt_identity
                if not get_jwt_identity():
                    return jsonify({"status": "error", "message": "Authentication required."}), 401
            except Exception:
                return jsonify({"status": "error", "message": "Authentication required."}), 401
        try:
            with db.engine.connect() as connection:
                connection.execute(text("SELECT 1"))

            return jsonify({
                "status": "connected",
                "database": "nyumbaflow"
            })
        except Exception:
            app.logger.exception("Database connection failed")
            return jsonify({
                "status": "error",
                "message": "Database connection failed. Check the backend logs."
            }), 500

    @app.get("/api/openapi.json")
    def openapi_spec():
        """Minimal OpenAPI 3 spec generated from the live route map (M8)."""
        paths = {}
        for rule in sorted(app.url_map.iter_rules(), key=lambda r: str(r)):
            if rule.endpoint == "static" or not str(rule).startswith("/api"):
                continue
            path = str(rule)
            ops = {}
            for method in sorted(rule.methods - {"HEAD", "OPTIONS"}):
                ops[method.lower()] = {
                    "summary": rule.endpoint,
                    "responses": {"200": {"description": "OK"}, "400": {"description": "Bad request"},
                                  "401": {"description": "Unauthorized"}, "403": {"description": "Forbidden"},
                                  "404": {"description": "Not found"}, "409": {"description": "Conflict"}},
                }
            paths.setdefault(path, {}).update(ops)
        return jsonify({
            "openapi": "3.0.3",
            "info": {"title": "NyumbaFlow API", "version": "1.0.0",
                     "description": "Kenyan rental property management API. List endpoints accept ?page=&per_page= (per_page capped at 100) and return total/page/per_page alongside the existing count field."},
            "paths": paths,
        })

    return app


app = create_app()

import models #Register models for Flask-Migrate

if __name__ == "__main__":
    app.run(debug=os.getenv("FLASK_DEBUG", "").lower() in {"1", "true", "yes"}, host="0.0.0.0", port=int(os.getenv("PORT", "5000")))
