"""Tenant self-service portal (Phase 2.5).

Landlords invite a tenant with a magic link (hashed token, 30 days).
Tenants present it as X-Tenant-Token to read their statement, receipts,
balance, and the PayBill they'd use to pay. No tenant passwords.
"""
import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from authorization import get_current_landlord_id
from extensions import db
from mailer import send_email
from models import (
    Lease, Payment, PropertyPayBillConfiguration, Tenant, TenantAccessToken,
    Unit, Invoice, Charge, PaymentAllocation,
)

tenant_portal_bp = Blueprint("tenant_portal", __name__, url_prefix="/api/tenant-portal")


def _hash(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def _current_tenant():
    raw = (request.headers.get("X-Tenant-Token") or "").strip()
    if not raw:
        return None, None
    record = TenantAccessToken.query.filter_by(token_hash=_hash(raw)).first()
    if record is None or record.revoked_at is not None:
        return None, None
    if record.expires_at <= datetime.now(timezone.utc):
        return None, None
    tenant = db.session.get(Tenant, record.tenant_id)
    if tenant is None or tenant.owner_id != record.landlord_id:
        return None, None
    record.last_used_at = datetime.now(timezone.utc)
    db.session.commit()
    return tenant, record


def _open_balance(tenant_id):
    invoices = (
        Invoice.query.join(Lease, Invoice.lease_id == Lease.id)
        .filter(Lease.tenant_id == tenant_id, Invoice.status == "issued")
        .order_by(Invoice.period_start, Invoice.id).all()
    )
    rows, total = [], Decimal("0.00")
    for inv in invoices:
        billed = Decimal("0.00")
        paid = Decimal("0.00")
        for charge in inv.charges:
            billed += Decimal(charge.amount)
            paid += sum((Decimal(a.amount) for a in charge.allocations), Decimal("0.00"))
        balance = billed - paid
        if balance > 0:
            total += balance
        rows.append({
            "invoice_id": inv.id, "period_start": inv.period_start.isoformat(),
            "period_end": inv.period_end.isoformat(), "due_date": inv.due_date.isoformat(),
            "purpose": inv.purpose, "billed": str(billed), "paid": str(paid),
            "balance": str(balance),
        })
    return rows, total


def _paybill_info(tenant):
    lease = Lease.query.filter_by(tenant_id=tenant.id, is_active=True).first()
    if lease is None:
        return None
    unit = db.session.get(Unit, lease.unit_id)
    if unit is None:
        return None
    config = PropertyPayBillConfiguration.query.filter_by(
        property_id=unit.property_id, is_active=True).first()
    if config is None:
        return {"account_reference": unit.unit_number, "business_shortcode": None}
    return {
        "business_shortcode": config.business_shortcode,
        "account_reference": unit.unit_number,
    }


@tenant_portal_bp.post("/invitations")
@jwt_required()
def create_invitation():
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    data = request.get_json(silent=True) or {}
    tenant_id = data.get("tenant_id")
    if isinstance(tenant_id, bool) or not isinstance(tenant_id, int):
        return jsonify({"error": "tenant_id is required."}), 400
    tenant = Tenant.query.filter_by(id=tenant_id, owner_id=landlord_id).first()
    if tenant is None:
        return jsonify({"error": "Tenant not found."}), 404
    raw = secrets.token_urlsafe(32)
    record = TenantAccessToken(
        tenant_id=tenant.id, landlord_id=landlord_id,
        token_hash=_hash(raw),
        expires_at=datetime.now(timezone.utc) + timedelta(days=30),
    )
    db.session.add(record)
    db.session.commit()
    base = os.getenv("APP_BASE_URL", "http://localhost:5173").rstrip("/")
    link = f"{base}/tenant-portal?token={raw}"
    try:
        send_email(tenant.email, "Your NyumbaFlow tenant portal",
                   f"Hi {tenant.full_name},\n\nView your rent statement and receipts here:\n{link}\n\nThis link expires in 30 days.\n")
    except Exception:
        pass
    return jsonify({
        "token": raw, "portal_url": link, "tenant_id": tenant.id,
        "expires_at": record.expires_at.isoformat(),
    }), 201


@tenant_portal_bp.get("/me")
def portal_me():
    tenant, _ = _current_tenant()
    if tenant is None:
        return jsonify({"error": "Invalid or expired tenant portal token."}), 401
    return jsonify({"tenant": {
        "id": tenant.id, "full_name": tenant.full_name, "email": tenant.email,
        "phone_number": tenant.phone_number,
    }}), 200


@tenant_portal_bp.get("/statement")
def portal_statement():
    tenant, _ = _current_tenant()
    if tenant is None:
        return jsonify({"error": "Invalid or expired tenant portal token."}), 401
    rows, total = _open_balance(tenant.id)
    return jsonify({"invoices": rows, "open_balance": str(total), "currency": "KES"}), 200


@tenant_portal_bp.get("/balance")
def portal_balance():
    tenant, _ = _current_tenant()
    if tenant is None:
        return jsonify({"error": "Invalid or expired tenant portal token."}), 401
    _, total = _open_balance(tenant.id)
    return jsonify({
        "open_balance": str(total), "currency": "KES",
        "paybill": _paybill_info(tenant),
    }), 200


@tenant_portal_bp.get("/receipts")
def portal_receipts():
    tenant, _ = _current_tenant()
    if tenant is None:
        return jsonify({"error": "Invalid or expired tenant portal token."}), 401
    payments = (
        Payment.query.filter_by(tenant_id=tenant.id)
        .order_by(Payment.received_at.desc(), Payment.id.desc()).all()
    )
    out = []
    for p in payments:
        out.append({
            "payment_id": p.id, "amount": str(p.amount), "currency": p.currency,
            "method": p.method, "reference": p.reference,
            "received_at": p.received_at.isoformat(),
            "receipt": {
                "receipt_number": p.receipt.receipt_number,
                "issued_at": p.receipt.issued_at.isoformat(),
            } if p.receipt else None,
        })
    return jsonify({"receipts": out, "count": len(out)}), 200
