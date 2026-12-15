"""Tenant messaging: WhatsApp-first with SMS fallback, provider-agnostic.

Delivery goes through a generic HTTP webhook configured by env
(MESSAGING_WEBHOOK_URL / MESSAGING_API_KEY) so any aggregator
(Africa's Talking, Twilio, ...) can be plugged in without code changes.
With no webhook configured, messages are recorded as 'queued' and
logged (dev/null provider) — never silently dropped. Every attempt
is written to MessageLog.
"""
import os
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

BUSINESS_TIMEZONE = ZoneInfo("Africa/Nairobi")

import requests
from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError

from authorization import get_current_landlord_id
from extensions import db
from pagination import page_fields, paginate
from models import Charge, Invoice, Lease, MessageLog, PaymentAllocation, Tenant, Unit, Property
from sqlalchemy import func, or_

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
        body=text,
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
    idempotency_key = None
    if template == "overdue":
        # M3.1: manual overdue reminders share the scheduler's 7-day
        # cadence: a send anchors the weekly cycle for both paths, and
        # repeats inside the cycle return the anchoring message (200,
        # deduplicated) without contacting the provider again.
        business_date = datetime.now(BUSINESS_TIMEZONE).date()
        idempotency_key = weekly_overdue_reminder_key(tenant.id, business_date)
        if idempotency_key is None:
            anchor = (
                MessageLog.query.filter_by(tenant_id=tenant.id, template="overdue")
                .filter(MessageLog.status.in_(("sent", "queued")))
                .order_by(MessageLog.created_at.desc(), MessageLog.id.desc())
                .first()
            )
            return jsonify({
                "message": _log_dict(anchor) if anchor else None,
                "deduplicated": True,
            }), 200
    log = send_tenant_message(landlord_id, tenant, template, {
        "amount": data.get("amount"), "due_date": data.get("due_date"),
    }, idempotency_key=idempotency_key)
    db.session.commit()
    return jsonify({"message": _log_dict(log)}), 201


def arrears_reminder_targets(landlord_id, business_date, property_id=None):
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
    query = (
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
    )
    if property_id is not None:
        query = query.filter(Property.id == property_id)
    return query.all()


def send_arrears_reminders_for_landlord(landlord_id, business_date=None, idempotency_key_for=None, property_id=None):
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
    for tenant, balance in arrears_reminder_targets(landlord_id, business_date, property_id=property_id):
        key = idempotency_key_for(tenant) if idempotency_key_for else None
        if idempotency_key_for is not None and key is None:
            continue  # cadence gate: already reminded within this cycle
        logs.append(send_tenant_message(
            landlord_id, tenant, "overdue", {"amount": str(balance)},
            idempotency_key=key,
        ))
    return logs


@messaging_bp.post("/arrears-reminders")
@jwt_required()
def send_arrears_reminders():
    """Send an 'overdue' reminder to every tenant with an overdue issued balance.

    Shares the scheduler's 7-day cadence + idempotency keys (weekly
    cycle anchored on MessageLog history): repeated manual clicks
    cannot bypass the cadence or duplicate a scheduled send.
    """
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    business_date = datetime.now(BUSINESS_TIMEZONE).date()
    body = request.get_json(silent=True) or {}
    raw_property_id = body.get("property_id") or request.args.get("property_id")
    property_id = None
    if raw_property_id is not None:
        try:
            property_id = int(raw_property_id)
        except (TypeError, ValueError):
            return jsonify({"error": "property_id must be a positive integer."}), 400
        if property_id <= 0:
            return jsonify({"error": "property_id must be a positive integer."}), 400
        if Property.query.filter_by(id=property_id, owner_id=landlord_id).first() is None:
            return jsonify({"error": "Property not found."}), 404
    logs = send_arrears_reminders_for_landlord(
        landlord_id, business_date,
        idempotency_key_for=lambda tenant: weekly_overdue_reminder_key(tenant.id, business_date),
        property_id=property_id,
    )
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
    query = (
        MessageLog.query.filter_by(landlord_id=landlord_id)
        .order_by(MessageLog.created_at.desc(), MessageLog.id.desc())
    )
    logs, total, page, per_page = paginate(query, request.args)
    return jsonify({"messages": [_log_dict(l) for l in logs], **page_fields(total, page, per_page)}), 200


def _paid_by_charge_subquery():
    return (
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


def weekly_overdue_reminder_key(tenant_id, business_date):
    """Idempotency key for this tenant's current 7-day overdue cycle, or None to skip.

    Cadence is anchored on persistent MessageLog history (the most
    recent sent/queued 'overdue' message), NOT on the oldest invoice —
    so paying off the oldest invoice does not reset the cycle, and a
    newly overdue invoice does not start a fresh one early. A failed
    delivery inside the current cycle reuses its key (in-place retry);
    sent/queued rows are terminal anchors. Returns None when a
    sent/queued reminder was already recorded <7 days ago.
    """
    from datetime import timedelta
    recent = (
        MessageLog.query.filter_by(tenant_id=tenant_id, template="overdue")
        .order_by(MessageLog.created_at.desc(), MessageLog.id.desc())
        .limit(10).all()
    )
    def _business_day(log):
        return log.created_at.astimezone(BUSINESS_TIMEZONE).date()

    def _anchor_day(log):
        # Prefer the cycle anchor embedded in the idempotency key
        # (overdue:{tenant}:{anchor}) — it is in business-date terms,
        # unlike created_at (wall clock), so explicit/backfilled
        # business dates cadence correctly.
        key = log.idempotency_key or ""
        suffix = key.rsplit(":", 1)[-1]
        try:
            return date.fromisoformat(suffix)
        except ValueError:
            return _business_day(log)

    for log in recent:
        if log.status in ("sent", "queued"):
            anchor = _anchor_day(log)
            if (business_date - anchor).days < 7:
                return None
            return f"overdue:{tenant_id}:{(anchor + timedelta(days=7)).isoformat()}"
    for log in recent:
        if log.status == "failed" and log.idempotency_key:
            if (business_date - _business_day(log)).days < 7:
                return log.idempotency_key  # retry same cycle/key
    return f"overdue:{tenant_id}:{business_date.isoformat()}"


def rent_due_reminder_targets(landlord_id, business_date):
    """(tenant, invoice, balance) for issued invoices due within the catch-up window.

    Window: due_date in [business_date - 7 days, business_date]. This
    recovers reminders missed during short scheduler downtime without
    a first-deployment burst across months of old arrears (older
    invoices are covered by the weekly overdue reminders instead, so
    tenants are never left without communication). Paid
    (zero-balance) and void/draft invoices excluded.
    """
    paid = _paid_by_charge_subquery()
    rows = (
        db.session.query(
            Tenant, Invoice, func.coalesce(func.sum(Charge.amount - paid.c.paid), 0),
        )
        .join(Lease, Lease.tenant_id == Tenant.id)
        .join(Invoice, Invoice.lease_id == Lease.id)
        .join(Unit, Lease.unit_id == Unit.id)
        .join(Property, Unit.property_id == Property.id)
        .join(Charge, Charge.invoice_id == Invoice.id)
        .outerjoin(paid, paid.c.charge_id == Charge.id)
        .filter(Property.owner_id == landlord_id, Tenant.owner_id == landlord_id,
                Invoice.status == "issued",
                Invoice.due_date <= business_date,
                Invoice.due_date >= business_date - timedelta(days=7))
        .group_by(Tenant.id, Invoice.id)
        .having(func.coalesce(func.sum(Charge.amount - paid.c.paid), 0) > 0)
        .order_by(Invoice.due_date, Invoice.id)
        .all()
    )
    return [(tenant, invoice, balance) for tenant, invoice, balance in rows]


def send_rent_due_reminders_for_landlord(landlord_id, business_date=None):
    """Send 'rent_due' reminders for invoices due on/before business_date.

    Stable per-invoice idempotency key ``rentdue:{invoice_id}:{due_date}``
    — one reminder per invoice ever (failed deliveries retry in place
    under B1 semantics). Flushes only; caller commits.
    """
    if business_date is None:
        business_date = datetime.now(BUSINESS_TIMEZONE).date()
    logs = []
    for tenant, invoice, balance in rent_due_reminder_targets(landlord_id, business_date):
        logs.append(send_tenant_message(
            landlord_id, tenant, "rent_due",
            {"amount": str(balance), "due_date": invoice.due_date.isoformat()},
            idempotency_key=f"rentdue:{invoice.id}:{invoice.due_date.isoformat()}",
        ))
    return logs


def flush_queued_messages(limit=100):
    """Outbox flush (M5): re-attempt delivery of queued messages.

    Oldest first, committed per row (small independently-committed
    units). Outcomes: sent → terminal; failed → retryable via the B1
    failed-row path; queued again (webhook still unset) → stays queued
    for the next flush. Legacy queued rows without a stored body are
    marked failed with an explicit reason (content cannot be
    reconstructed safely). Returns counts dict.
    """
    counts = {"attempted": 0, "sent": 0, "queued": 0, "failed": 0, "commit_failures": 0}
    # Retryable set: queued rows awaiting (re)delivery, plus failed rows
    # carrying an idempotency key (in-place retry of the same row).
    # Keyless failed rows stay failed for manual intervention; sent
    # rows are terminal and never selected again.
    rows = (
        MessageLog.query.filter(
            or_(
                MessageLog.status == "queued",
                (MessageLog.status == "failed") & MessageLog.idempotency_key.isnot(None),
            )
        )
        .order_by(MessageLog.created_at.asc(), MessageLog.id.asc())
        .limit(limit).all()
    )
    for log in rows:
        counts["attempted"] += 1
        log_id = log.id
        try:
            if not log.body:
                log.status = "failed"
                log.error = "Queued message has no stored body; cannot redeliver."
                counts["failed"] += 1
                db.session.commit()
                continue
            status, provider_id, error = _deliver(log.channel, log.recipient, log.body)
            log.status = status
            log.error = error
            if status == "sent":
                log.provider_message_id = provider_id
                log.sent_at = datetime.now(timezone.utc)
                counts["sent"] += 1
            elif status == "queued":
                counts["queued"] += 1
            else:
                counts["failed"] += 1
            db.session.commit()
        except Exception as exc:
            # Per-row isolation: roll back only this row's transaction,
            # best-effort mark it failed in a fresh transaction, then
            # continue. If even that commit fails the session/DB is
            # unusable — abort the batch loudly rather than pretend
            # success. (Provider may have accepted before a failed
            # commit: at-least-once, a later retry may re-send.)
            db.session.rollback()
            counts["commit_failures"] += 1
            try:
                row = db.session.get(MessageLog, log_id)
                if row is not None:
                    row.status = "failed"
                    row.error = f"Outbox commit failed: {exc}"[:500]
                    db.session.commit()
            except Exception:
                db.session.rollback()
                raise
    return counts
