import hashlib
import secrets
from datetime import datetime, timedelta, timezone

from flask import Blueprint, current_app, request, jsonify
from sqlalchemy import func
from flask_jwt_extended import (
    create_access_token, create_refresh_token, get_jwt, jwt_required,
    get_jwt_identity,
)

from extensions import db
from pagination import page_fields, paginate
from mailer import send_password_reset_email
from models import PasswordResetToken, Subscription, User
from rate_limit import auth_limiter


auth_bp = Blueprint("auth", __name__, url_prefix="/api/auth")


def _token_version(user):
    return int(getattr(user, "token_version", 0) or 0)


def _issue_tokens(user):
    tv = _token_version(user)
    access = create_access_token(identity=str(user.id), additional_claims={"tv": tv, "type": "access"})
    refresh = create_refresh_token(identity=str(user.id), additional_claims={"tv": tv, "type": "refresh"})
    return access, refresh


def _tv_mismatch(user):
    """True only when a tv claim is present and stale (legacy/test tokens have none)."""
    claims = get_jwt() or {}
    return "tv" in claims and int(claims["tv"]) != _token_version(user)


def _too_many(key, limit, window):
    return not auth_limiter.allow(key, limit, window)


def _client_ip():
    """Rate-limit identity IP.

    Behind the trusted nginx frontend, remote_addr is the proxy for
    everyone — use X-Real-IP / last X-Forwarded-For hop ONLY when the
    immediate peer is an explicitly trusted proxy (same config as
    Daraja callback verification); otherwise the peer address.
    """
    remote = request.remote_addr or ""
    trusted_raw = current_app.config.get("DARAJA_TRUSTED_PROXY_IPS") or ""
    trusted = {part.strip() for part in str(trusted_raw).split(",") if part.strip()}
    if remote in trusted:
        real_ip = (request.headers.get("X-Real-IP") or "").strip()
        if real_ip:
            return real_ip
        forwarded = [part.strip() for part in (request.headers.get("X-Forwarded-For") or "").split(",") if part.strip()]
        if forwarded:
            return forwarded[-1]
    return remote


@auth_bp.post("/register")
def register():
    if _too_many(f"register:{_client_ip()}", 20, 3600):
        return jsonify({"error": "Too many registration attempts. Try again later."}), 429
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be valid JSON!"}), 400

    full_name = data.get("full_name")
    email = data.get("email")
    password = data.get("password")
    role = data.get("role", "landlord")

    if not all(isinstance(value, str) for value in (full_name, email, password, role)):
        return jsonify({
            "error": "Full name, email, password, and role must be strings."
        }), 400

    full_name = full_name.strip()
    email = email.strip().lower()
    role = role.strip().lower()

    if not full_name or len(full_name) > 120:
        return jsonify({
            "error": "Full name is required and must be at most 120 characters!"
        }), 400

    if not email or len(email) > 255 or "@" not in email:
        return jsonify({"error": "A valid email address is required!"}), 400

    if len(password) < 12 or len(password) > 128:
        return jsonify({
            "error": "Password must be between 12 and 128 characters."
        }), 400

    if role not in {"landlord", "manager"}:
        return jsonify({"error": "Invalid role!"}), 400

    # A public registration endpoint must never let someone grant themselves
    # manager privileges. Manager accounts will be provisioned by an authorized
    # landlord through a separate workflow.
    if role != "landlord":
        return jsonify({
            "error": "Manager accounts must be created by an authorized landlord!"
        }), 403

    existing_user = db.session.query(User.id).filter(
        func.lower(User.email) == email
    ).first()

    if existing_user:
        return jsonify({"error": "An account with this email already exists!"}), 409

    user = User(
        full_name=full_name,
        email=email,
        role="landlord",
    )
    user.set_password(password)

    try:
        db.session.add(user)
        db.session.flush()
        # M1: every landlord starts on a 14-day trial row at registration
        # so subscription gating cannot be bypassed by never calling the
        # billing endpoints (authorization.subscription_allows).
        import os as _os
        from decimal import Decimal as _Decimal
        trial_price = _Decimal(_os.getenv("SUBSCRIPTION_PRICE_PER_UNIT_KES", "50"))
        db.session.add(Subscription(
            landlord_id=user.id, status="trial", price_per_unit=trial_price,
            trial_ends_at=datetime.now(timezone.utc) + timedelta(days=14),
            current_period_end=datetime.now(timezone.utc) + timedelta(days=14),
        ))
        db.session.commit()
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Account registration failed")
        return jsonify({"error": "Unable to create account right now!"}), 500

    access_token, refresh_token = _issue_tokens(user)

    return jsonify({
        "message": "Account created successfully.",
        "user": {
            "id": user.id,
            "full_name": user.full_name,
            "email": user.email,
            "role": user.role,
        },
        "access_token": access_token,
        "refresh_token": refresh_token,
    }), 201


@auth_bp.post("/login")
def login():
    data = request.get_json(silent=True)

    if not isinstance(data, dict):
        return jsonify(
            {
                "error": "Request body must be valid JSON!"
            }
        ), 400

    email = data.get("email")
    password = data.get("password")

    if not isinstance(email, str) or not isinstance(password, str):
        return jsonify(
            {
                "error": "Email and password are required!"
            }
        ), 400

    email = email.strip().lower()

    if not email or not password:
        return jsonify(
            {
                "error": "Email and password are required!"
            }
        ), 400

    if _too_many(f"login:{_client_ip()}:{email}", 10, 60):
        return jsonify({"error": "Too many login attempts. Try again shortly."}), 429

    user = User.query.filter(
        func.lower(User.email) == email
    ).first()

    if user is None or not user.check_password(password) or getattr(user, "is_active", True) is False:
        return jsonify(
            {
                "error": "Invalid email or password!"
            }
        ), 401

    access_token, refresh_token = _issue_tokens(user)

    return jsonify(
        {
            "message": "Login successful!",
            "user": {
                "id": user.id,
                "full_name": user.full_name,
                "email": user.email,
                "role": user.role,
            },
            "access_token": access_token,
            "refresh_token": refresh_token,
        }
    ), 200


@auth_bp.post("/refresh")
@jwt_required(refresh=True)
def refresh():
    user = db.session.get(User, int(get_jwt_identity()))
    if user is None or _tv_mismatch(user):
        return jsonify({"error": "Session is no longer valid. Please log in again."}), 401
    access_token, refresh_token = _issue_tokens(user)
    return jsonify({"access_token": access_token, "refresh_token": refresh_token}), 200


@auth_bp.post("/logout")
@jwt_required()
def logout():
    user = db.session.get(User, int(get_jwt_identity()))
    if user is None:
        return jsonify({"error": "User account not found."}), 404
    # Revokes all access/refresh tokens carrying the old tv claim.
    user.token_version = _token_version(user) + 1
    db.session.commit()
    return jsonify({"message": "Logged out successfully."}), 200


@auth_bp.post("/password-reset/request")
def password_reset_request():
    data = request.get_json(silent=True) or {}
    email = data.get("email")
    generic = jsonify({"message": "If that email has an account, a reset link has been sent."}), 200
    if not isinstance(email, str):
        return generic
    email = email.strip().lower()
    if _too_many(f"pwreset:{_client_ip()}:{email}", 5, 3600):
        return generic
    user = User.query.filter(func.lower(User.email) == email).first()
    if user is None:
        return generic
    raw_token = secrets.token_urlsafe(32)
    record = PasswordResetToken(
        user_id=user.id,
        token_hash=hashlib.sha256(raw_token.encode()).hexdigest(),
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db.session.add(record)
    db.session.commit()
    try:
        send_password_reset_email(user, raw_token)
    except Exception:
        current_app.logger.exception("Password reset email failed")
    return generic


@auth_bp.post("/password-reset/confirm")
def password_reset_confirm():
    data = request.get_json(silent=True) or {}
    token = data.get("token")
    password = data.get("password")
    if not isinstance(token, str) or not isinstance(password, str):
        return jsonify({"error": "Token and password are required!"}), 400
    if len(password) < 12 or len(password) > 128:
        return jsonify({"error": "Password must be between 12 and 128 characters."}), 400
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    record = PasswordResetToken.query.filter_by(token_hash=token_hash).first()
    now = datetime.now(timezone.utc)
    if record is None or record.used_at is not None or record.expires_at <= now:
        return jsonify({"error": "This reset link is invalid or expired."}), 400
    user = db.session.get(User, record.user_id)
    if user is None:
        return jsonify({"error": "This reset link is invalid or expired."}), 400
    user.set_password(password)
    user.token_version = _token_version(user) + 1
    record.used_at = now
    db.session.commit()
    access_token, refresh_token = _issue_tokens(user)
    return jsonify({
        "message": "Password updated successfully.",
        "access_token": access_token,
        "refresh_token": refresh_token,
    }), 200


@auth_bp.get("/me")
@jwt_required()
def get_current_user():
    user_id = get_jwt_identity()

    user = db.session.get(User, int(user_id))

    if user is None:
        return jsonify({"error": "User account not found."}), 404
    if _tv_mismatch(user):
        return jsonify({"error": "Session is no longer valid. Please log in again."}), 401

    return jsonify({
        "user": {
            "id": user.id,
            "full_name": user.full_name,
            "email": user.email,
            "role": user.role,
        }
    }), 200


def _manager_dict(user):
    return {
        "id": user.id, "full_name": user.full_name, "email": user.email,
        "role": user.role, "landlord_id": user.landlord_id,
        "is_active": bool(getattr(user, "is_active", True)),
    }


@auth_bp.post("/managers")
@jwt_required()
def create_manager():
    """Landlord provisions a manager scoped to their own portfolio."""
    from authorization import require_landlord_account
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    data = request.get_json(silent=True) or {}
    full_name, email, password = data.get("full_name"), data.get("email"), data.get("password")
    if not all(isinstance(v, str) for v in (full_name, email, password)):
        return jsonify({"error": "full_name, email and password must be strings."}), 400
    email = email.strip().lower()
    if not full_name.strip() or len(full_name.strip()) > 120 or "@" not in email or len(email) > 255:
        return jsonify({"error": "A valid full name and email are required!"}), 400
    if len(password) < 12 or len(password) > 128:
        return jsonify({"error": "Password must be between 12 and 128 characters."}), 400
    if db.session.query(User.id).filter(func.lower(User.email) == email).first():
        return jsonify({"error": "An account with this email already exists!"}), 409
    manager = User(full_name=full_name.strip(), email=email, role="manager", landlord_id=landlord_id)
    manager.set_password(password)
    db.session.add(manager)
    db.session.commit()
    return jsonify({"manager": _manager_dict(manager)}), 201


@auth_bp.get("/managers")
@jwt_required()
def list_managers():
    from authorization import require_landlord_account
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    query = User.query.filter_by(role="manager", landlord_id=landlord_id).order_by(User.id)
    managers, total, page, per_page = paginate(query, request.args)
    return jsonify({"managers": [_manager_dict(m) for m in managers], **page_fields(total, page, per_page)}), 200


@auth_bp.patch("/managers/<int:manager_id>")
@jwt_required()
def update_manager(manager_id):
    from authorization import require_landlord_account
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    manager = User.query.filter_by(id=manager_id, role="manager", landlord_id=landlord_id).first()
    if manager is None:
        return jsonify({"error": "Manager not found."}), 404
    data = request.get_json(silent=True) or {}
    if "is_active" in data:
        if not isinstance(data["is_active"], bool):
            return jsonify({"error": "is_active must be a boolean."}), 400
        manager.is_active = data["is_active"]
        if not data["is_active"]:
            manager.token_version = int(getattr(manager, "token_version", 0) or 0) + 1
    db.session.commit()
    return jsonify({"manager": _manager_dict(manager)}), 200
