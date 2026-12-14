"""Tenant messaging: WhatsApp-first with SMS fallback, provider-agnostic.

Delivery goes through a generic HTTP webhook configured by env
(MESSAGING_WEBHOOK_URL / MESSAGING_API_KEY) so any aggregator
(Africa's Talking, Twilio, ...) can be plugged in without code changes.
With no webhook configured, messages are recorded as 'queued' and
logged (dev/null provider) — never silently dropped. Every attempt
is written to MessageLog.
"""
import os
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

BUSINESS_TIMEZONE = ZoneInfo("Africa/Nairobi")

import requests
from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from authorization import get_current_landlord_id
from extensions import db
from models import Charge, Invoice, Lease, MessageLog, PaymentAllocation, Tenant, Unit, Property
from sqlalchemy import func

messaging_bp = Blueprint("messaging", __name__, url_prefix="/api/messaging")

TEMPLATES = ("rent_due", "overdue", "payment_received")


def _render(template, params):
    amount = params.get("amount")
    due = params.get("due_date")
    if template == "rent_due":
        return (f"Hello {params.get('tenant_name','')}, rent of KES {amount} "
                f"is due on {due}. Please pay via your PayBill account reference.")
    if template == "overdue":
        return (f"Hello {params.get('tenant_name','')}, KES {amount} is overdue "
                f"(due {due}). Please pay via your PayBill account reference or contact your landlord.")
    if template == "payment_received":
        return (f"Hello {params.get('tenant_name','')}, we received KES {amount}. "
                "Thank you. A receipt is available from your landlord.")
    return ""


def _deliver(channel, recipient, text):
    """Return (status, provider_message_id, error)."""
    url = os.getenv("MESSAGING_WEBHOOK_URL")
    if not url:
        current_app.logger.info("Messaging webhook unset; %s to %s queued", channel, recipient)
        return "queued", None, None
    headers = {}
    if os.getenv("MESSAGING_API_KEY"):
        headers["Authorization"] = f"Bearer {os.environ['MESSAGING_API_KEY']}"
    try:
        resp = requests.post(
            url,
            json={"channel": channel, "to": recipient, "text": text},
            headers=headers,
            timeout=10,
        )
        if resp.ok:
            try:
                pid = resp.json().get("id") or resp.json().get("message_id")
            except Exception:
                pid = None
            return "sent", pid, None
        return "failed", None, f"Provider HTTP {resp.status_code}"
    except Exception as exc:  # provider unreachable etc.
        return "failed", None, str(exc)[:500]


def send_tenant_message(landlord_id, tenant, template, params=None, idempotency_key=None):
    """Send via WhatsApp if enabled+phone, else SMS; respect opt-out. Logs every attempt.

    Idempotency (Phase B1): with ``idempotency_key``, the log row is
    CLAIMED first (INSERT inside a SAVEPOINT; unique index on the key)
    before any provider call. A duplicate key — sequential or racing —
    returns the existing row without sending again, and the savepoint
    rollback preserves the caller's outer transaction. Exception: a
    row whose delivery FAILED (provider error) may be retried in place
    by a later call with the same key (row-locked); sent/queued/skipped
    rows are terminal and never re-sent. Without a key, behavior is
    exactly as before.

    Delivery guarantee: at-least-once, NOT exactly-once. The claim only
    becomes durable when the CALLER commits; a crash after the provider
    accepts the message but before that commit rolls the claim back, so
    a retry may re-send. True exactly-once would require provider-side
    idempotency keys, which the webhook contract does not offer.
    """
    params = params or {}
    params.setdefault("tenant_name", tenant.full_name)
    text = _render(template, params)
    log = MessageLog(
        landlord_id=landlord_id, tenant_id=tenant.id, template=template,
        # Placeholder for the claim insert; the delivery logic below
        # always overwrites channel before the final flush.
        channel="sms" if idempotency_key else None,
        recipient=tenant.phone_number, idempotency_key=idempotency_key,
    )
    if idempotency_key:
        existing = MessageLog.query.filter_by(idempotency_key=idempotency_key).first()
        if existing is not None and existing.status != "failed":
            return existing
        if existing is not None:
            # Retry a previously FAILED delivery in place (same row/key):
            # lock the row so concurrent retries serialize, then re-check
            # its status under the lock. Terminal states (sent/queued/
            # skipped) above are returned without re-sending; only a
            # provider failure may be retried by a later call.
            locked = (
                MessageLog.query.filter_by(idempotency_key=idempotency_key)
                .with_for_update().populate_existing().first()
            )
            if locked is not None:
                if locked.status != "failed":
                    return locked
                log = locked
                log.status = "queued"
                log.error = None
                log.provider_message_id = None
                log.sent_at = None
                db.session.flush()
            else:
                existing = None  # row vanished concurrently; claim afresh below
        if existing is None:
            try:
                with db.session.begin_nested():
                    db.session.add(log)
                    db.session.flush()
            except IntegrityError:
                # Lost the race (or duplicate committed concurrently):
                # savepoint rollback leaves the caller's transaction intact.
                existing = MessageLog.query.filter_by(idempotency_key=idempotency_key).first()
                if existing is not None:
                    return existing
                raise
    if getattr(tenant, "messaging_opt_out", False):
        log.channel = "sms"
        log.status = "skipped"
        log.error = "Tenant opted out of messaging"
    elif not tenant.phone_number:
        log.channel = "sms"
        log.status = "skipped"
        log.error = "Tenant has no phone number"
    else:
        whatsapp = bool(getattr(tenant, "whatsapp_enabled", False))
        # WhatsApp first; fall back to SMS when the provider rejects it.
        channels = ["whatsapp", "sms"] if whatsapp else ["sms"]
        status, pid, error = "failed", None, None
        for channel in channels:
            status, pid, error = _deliver(channel, tenant.phone_number, text)
            if status in ("sent", "queued"):
                log.channel = channel
                break
            log.channel = channel
        log.status = status
        log.provider_message_id = pid
        log.error = error
        if status == "sent":
            log.sent_at = datetime.now(timezone.utc)
    db.session.add(log)
    db.session.flush()
    return log


def _log_dict(log):
    return {
        "id": log.id, "tenant_id": log.tenant_id, "channel": log.channel,
        "template": log.template, "recipient": log.recipient, "status": log.status,
        "provider_message_id": log.provider_message_id, "error": log.error,
        "created_at": log.created_at.isoformat(),
        "sent_at": log.sent_at.isoformat() if log.sent_at else None,
    }


@messaging_bp.post("/reminders/<int:tenant_id>")
@jwt_required()
def send_reminder(tenant_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    tenant = Tenant.query.filter_by(id=tenant_id, owner_id=landlord_id).first()
    if tenant is None:
        return jsonify({"error": "Tenant not found."}), 404
    data = request.get_json(silent=True) or {}
    template = data.get("template", "rent_due")
    if template not in TEMPLATES:
        return jsonify({"error": f"template must be one of {', '.join(TEMPLATES)}."}), 400
    log = send_tenant_message(landlord_id, tenant, template, {
        "amount": data.get("amount"), "due_date": data.get("due_date"),
    })
    db.session.commit()
    return jsonify({"message": _log_dict(log)}), 201


def arrears_reminder_targets(landlord_id, business_date):
    """(tenant, balance) pairs with overdue issued balances for one landlord.

    Reusable selection logic (no Flask request/JWT dependence);
    ``business_date`` is the explicit Nairobi business date.
    """
    paid = (
        db.session.query(
            Charge.id.label("charge_id"),
            func.coalesce(func.sum(func.coalesce(
                PaymentAllocation.amount, 0)), 0).label("paid"),
        )
        .outerjoin(PaymentAllocation,
                   PaymentAllocation.charge_id == Charge.id)
        .group_by(Charge.id)
        .subquery()
    )
    return (
        db.session.query(Tenant, func.coalesce(func.sum(Charge.amount - paid.c.paid), 0))
        .join(Lease, Lease.tenant_id == Tenant.id)
        .join(Invoice, Invoice.lease_id == Lease.id)
        .join(Unit, Lease.unit_id == Unit.id)
        .join(Property, Unit.property_id == Property.id)
        .join(Charge, Charge.invoice_id == Invoice.id)
        .outerjoin(paid, paid.c.charge_id == Charge.id)
        .filter(Property.owner_id == landlord_id, Tenant.owner_id == landlord_id,
                Invoice.status == "issued", Invoice.due_date < business_date)
        .group_by(Tenant.id)
        .having(func.coalesce(func.sum(Charge.amount - paid.c.paid), 0) > 0)
        .all()
    )


def send_arrears_reminders_for_landlord(landlord_id, business_date=None, idempotency_key_for=None):
    """Send 'overdue' reminders to one landlord's overdue tenants.

    Flushes MessageLog rows only — the caller commits (endpoint or,
    later, the scheduler). Reuses send_tenant_message() provider,
    opt-out and fallback behavior unchanged. ``idempotency_key_for``
    (optional callable tenant -> str) supplies per-tenant dedupe keys
    for scheduled runs; omitted = legacy behavior (keyless sends).
    """
    if business_date is None:
        business_date = datetime.now(BUSINESS_TIMEZONE).date()
    logs = []
    for tenant, balance in arrears_reminder_targets(landlord_id, business_date):
        key = idempotency_key_for(tenant) if idempotency_key_for else None
        logs.append(send_tenant_message(
            landlord_id, tenant, "overdue", {"amount": str(balance)},
            idempotency_key=key,
        ))
    return logs


@messaging_bp.post("/arrears-reminders")
@jwt_required()
def send_arrears_reminders():
    """Send an 'overdue' reminder to every tenant with an overdue issued balance."""
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    logs = send_arrears_reminders_for_landlord(landlord_id)
    db.session.commit()
    return jsonify({
        "messages": [_log_dict(log) for log in logs],
        "count": len(logs),
    }), 201


@messaging_bp.get("/logs")
@jwt_required()
def list_message_logs():
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    logs = (
        MessageLog.query.filter_by(landlord_id=landlord_id)
        .order_by(MessageLog.created_at.desc(), MessageLog.id.desc())
        .limit(200)
        .all()
    )
    return jsonify({"messages": [_log_dict(l) for l in logs], "count": len(logs)}), 200
