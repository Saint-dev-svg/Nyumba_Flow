"""Phase 2.8: NyumbaFlow's own per-unit subscription billing.

Billable units = active units across the landlord's properties.
Price per unit from env SUBSCRIPTION_PRICE_PER_UNIT_KES (default 50).
Invoices are generated for the current calendar month; paying the exact
amount (via NyumbaFlow's own PayBill in production, reference recorded
here) marks the invoice paid and activates the subscription. Unpaid
past-due blocks access after the grace window (authorization.py).
"""
import calendar
import os
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

BUSINESS_TIMEZONE = ZoneInfo("Africa/Nairobi")

from flask import Blueprint, jsonify, request
from flask_jwt_extended import jwt_required

from authorization import require_landlord_account
from extensions import db
from models import (
    Property, Subscription, SubscriptionInvoice, SubscriptionPaymentCallback, Unit,
    record_audit,
)

billing_bp = Blueprint("billing", __name__, url_prefix="/api/billing")


def _validate_price_config():
    """Boot-time validation of SUBSCRIPTION_PRICE_PER_UNIT_KES (M8)."""
    _price()


def _price():
    """Configured per-unit price; invalid env fails loudly (no silent default)."""
    raw = os.getenv("SUBSCRIPTION_PRICE_PER_UNIT_KES", "50")
    try:
        price = Decimal(raw)
    except Exception:
        raise ValueError(f"Invalid SUBSCRIPTION_PRICE_PER_UNIT_KES: {raw!r}")
    if not price.is_finite() or price < 0:
        raise ValueError(f"Invalid SUBSCRIPTION_PRICE_PER_UNIT_KES: {raw!r}")
    return price


def _payment_code_for(invoice_id):
    return f"NF-{invoice_id}"


def _business_today():
    """Today in Africa/Nairobi (explicit business timezone for periods)."""
    return datetime.now(BUSINESS_TIMEZONE).date()


def billable_units(landlord_id):
    return (
        Unit.query.join(Property, Unit.property_id == Property.id)
        .filter(Property.owner_id == landlord_id, Unit.is_active.is_(True)).count()
    )


def get_or_create_subscription(landlord_id):
    sub = Subscription.query.filter_by(landlord_id=landlord_id).first()
    if sub is None:
        sub = Subscription(
            landlord_id=landlord_id, status="trial", price_per_unit=_price(),
            trial_ends_at=datetime.now(timezone.utc) + timedelta(days=14),
            current_period_end=datetime.now(timezone.utc) + timedelta(days=14),
        )
        db.session.add(sub)
        db.session.commit()
    return sub


def _sub_dict(sub, units=None):
    return {
        "id": sub.id, "landlord_id": sub.landlord_id, "status": sub.status,
        "price_per_unit": str(sub.price_per_unit),
        "billable_units": units if units is not None else billable_units(sub.landlord_id),
        "trial_ends_at": sub.trial_ends_at.isoformat() if sub.trial_ends_at else None,
        "current_period_end": sub.current_period_end.isoformat() if sub.current_period_end else None,
        "cancel_at_period_end": bool(getattr(sub, "cancel_at_period_end", False)),
        "cancelled_at": sub.cancelled_at.isoformat() if getattr(sub, "cancelled_at", None) else None,
    }


def _inv_dict(inv):
    return {
        "id": inv.id, "period_start": inv.period_start.isoformat(),
        "period_end": inv.period_end.isoformat(), "units_billed": inv.units_billed,
        "amount_due": str(inv.amount_due), "status": inv.status,
        "due_date": inv.due_date.isoformat(),
        "paid_at": inv.paid_at.isoformat() if inv.paid_at else None,
        "reference": inv.reference,
        "price_per_unit": str(inv.price_per_unit) if inv.price_per_unit is not None else None,
        "payment_code": inv.payment_code,
        "payment_method": inv.payment_method,
        "payment_verified": bool(getattr(inv, "payment_verified", False)),
    }


@billing_bp.get("/subscription")
@jwt_required()
def current_subscription():
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    sub = get_or_create_subscription(landlord_id)
    invoices = (
        SubscriptionInvoice.query.filter_by(subscription_id=sub.id)
        .order_by(SubscriptionInvoice.period_start.desc()).all()
    )
    return jsonify({
        "subscription": _sub_dict(sub),
        "invoices": [_inv_dict(i) for i in invoices],
        "payment_instructions": {
            "platform_paybill_shortcode": os.getenv("PLATFORM_PAYBILL_SHORTCODE") or None,
            "account_reference": "Your invoice payment code (NF-<invoice id>), shown on each open invoice.",
            "verified_note": "A payment is only verified when Safaricom's callback matches your invoice code and exact amount.",
        },
    }), 200


def generate_subscription_invoice_for_landlord(landlord_id, business_date):
    """Generate (or fetch existing) this period's subscription invoice.

    Reusable service (no Flask request/JWT dependence). ``business_date``
    (a date) selects the calendar-month period explicitly — callers pass
    Africa/Nairobi today. Returns (invoice, created, error) where error
    is None on success or "cancelled" if the subscription is cancelled.
    Duplicate prevention: SubscriptionInvoice unique period constraint.
    """
    sub = get_or_create_subscription(landlord_id)
    if sub.status == "cancelled":
        return None, False, "cancelled"
    period_start = business_date.replace(day=1)
    period_end = business_date.replace(day=calendar.monthrange(business_date.year, business_date.month)[1])
    existing = SubscriptionInvoice.query.filter_by(
        subscription_id=sub.id, period_start=period_start, period_end=period_end).first()
    if existing is not None:
        if not existing.payment_code:
            existing.payment_code = _payment_code_for(existing.id)
            if existing.price_per_unit is None:
                existing.price_per_unit = sub.price_per_unit
            db.session.commit()
        return existing, False, None
    units = billable_units(landlord_id)
    amount = units * Decimal(sub.price_per_unit)
    inv = SubscriptionInvoice(
        subscription_id=sub.id, period_start=period_start, period_end=period_end,
        units_billed=units, amount_due=amount, status="open",
        due_date=period_end, price_per_unit=sub.price_per_unit,
    )
    db.session.add(inv)
    try:
        db.session.flush()
        inv.payment_code = _payment_code_for(inv.id)
        db.session.commit()
    except Exception:
        # Concurrent generation (endpoint + scheduler): the unique
        # period constraint kept exactly one invoice — return it.
        db.session.rollback()
        existing = SubscriptionInvoice.query.filter_by(
            subscription_id=sub.id, period_start=period_start, period_end=period_end).first()
        if existing is None:
            raise
        if not existing.payment_code:
            existing.payment_code = _payment_code_for(existing.id)
            db.session.commit()
        return existing, False, None
    return inv, True, None


@billing_bp.post("/subscription/invoices/generate")
@jwt_required()
def generate_invoice():
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    inv, created, error = generate_subscription_invoice_for_landlord(
        landlord_id, _business_today()
    )
    if error == "cancelled":
        return jsonify({"error": "Subscription is cancelled."}), 409
    return jsonify({"invoice": _inv_dict(inv), "created": created}), 201 if created else 200


def _activate_subscription_payment(sub, inv, *, reference, verified, method, audit_action, audit_details=None):
    """Mark invoice paid + subscription active. Single activation path
    used by verified callback claims and manual reconciliation."""
    inv.status = "paid"
    inv.paid_at = datetime.now(timezone.utc)
    inv.reference = reference
    inv.payment_verified = bool(verified)
    inv.payment_method = method
    sub.status = "active"
    sub.cancel_at_period_end = False
    sub.cancelled_at = None
    sub.current_period_end = datetime.combine(
        inv.period_end, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=1)
    record_audit(sub.landlord_id, sub.landlord_id, audit_action,
                 "subscription_invoice", inv.id,
                 {"amount": str(inv.amount_due), "reference": reference,
                  "verified": bool(verified), **(audit_details or {})})


@billing_bp.post("/subscription/invoices/<int:invoice_id>/pay")
@jwt_required()
def pay_invoice(invoice_id):
    """Claim a provider-verified callback payment for this invoice.

    Self-certification is removed (M7): activation requires an existing
    verified Daraja callback (matched, this invoice, exact amount).
    """
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    sub = get_or_create_subscription(landlord_id)
    inv = SubscriptionInvoice.query.filter_by(id=invoice_id, subscription_id=sub.id).first()
    if inv is None:
        return jsonify({"error": "Subscription invoice not found."}), 404
    data = request.get_json(silent=True) or {}
    reference = data.get("reference")
    if inv.status == "paid":
        # Idempotent replay only for the exact settled reference.
        if reference and inv.reference == reference:
            return jsonify({"invoice": _inv_dict(inv), "subscription": _sub_dict(sub)}), 200
        return jsonify({"invoice": _inv_dict(inv)}), 200
    if inv.status == "void":
        return jsonify({"error": "Void subscription invoices cannot be paid."}), 409
    if not isinstance(reference, str) or not reference.strip():
        return jsonify({"error": "A Daraja payment reference (TransID) is required."}), 400
    reference = reference.strip()
    callback = SubscriptionPaymentCallback.query.filter_by(
        provider_transaction_id=reference).first()
    if (
        callback is None
        or callback.status != "matched"
        or callback.subscription_invoice_id != inv.id
        or Decimal(callback.amount or 0) != Decimal(inv.amount_due)
    ):
        return jsonify({"error": "Payment not verified: no matching Daraja callback for this invoice and amount."}), 409
    _activate_subscription_payment(
        sub, inv, reference=reference, verified=True,
        method="daraja_c2b", audit_action="subscription_payment_verified",
    )
    callback.status = "processed"
    callback.processed_at = datetime.now(timezone.utc)
    db.session.commit()
    return jsonify({"invoice": _inv_dict(inv), "subscription": _sub_dict(sub)}), 200


@billing_bp.post("/subscription/invoices/<int:invoice_id>/reconcile")
@jwt_required()
def reconcile_invoice(invoice_id):
    """Audited manual reconciliation (pilot fallback, NOT verified).

    Distinct from Daraja verification: payment_verified stays False,
    the UI must label it "Manually reconciled — not Daraja verified".
    """
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    sub = get_or_create_subscription(landlord_id)
    inv = SubscriptionInvoice.query.filter_by(id=invoice_id, subscription_id=sub.id).first()
    if inv is None:
        return jsonify({"error": "Subscription invoice not found."}), 404
    data = request.get_json(silent=True) or {}
    reference = data.get("reference")
    if inv.status == "paid":
        if (inv.payment_method == "manual_reconciliation" and reference
                and inv.reference == str(reference).strip()):
            return jsonify({"invoice": _inv_dict(inv), "subscription": _sub_dict(sub)}), 200
        return jsonify({"error": "Invoice is already paid."}), 409
    if inv.status == "void":
        return jsonify({"error": "Void subscription invoices cannot be paid."}), 409
    if not isinstance(reference, str) or not reference.strip() or len(reference.strip()) > 100:
        return jsonify({"error": "A payment reference is required."}), 400
    reference = reference.strip()
    try:
        amount = Decimal(str(data.get("amount")))
    except Exception:
        return jsonify({"error": "amount is required."}), 400
    if not amount.is_finite() or amount != Decimal(inv.amount_due):
        return jsonify({"error": "Payment must exactly match amount due.",
                        "amount_due": str(inv.amount_due)}), 409
    if SubscriptionInvoice.query.filter_by(reference=reference).first() is not None:
        return jsonify({"error": "This payment reference has already been used."}), 409
    note = data.get("note") if isinstance(data.get("note"), str) else None
    _activate_subscription_payment(
        sub, inv, reference=reference, verified=False,
        method="manual_reconciliation", audit_action="subscription_invoice_manual_reconcile",
        audit_details={"manual_reconciliation": True, "note": note},
    )
    db.session.commit()
    return jsonify({"invoice": _inv_dict(inv), "subscription": _sub_dict(sub)}), 200


@billing_bp.post("/subscription/cancel")
@jwt_required()
def cancel_subscription():
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    sub = get_or_create_subscription(landlord_id)
    if sub.status == "cancelled":
        return jsonify({"subscription": _sub_dict(sub)}), 200
    data = request.get_json(silent=True) or {}
    immediate = data.get("immediate") is True
    if immediate:
        sub.status = "cancelled"
        sub.cancel_at_period_end = False
        sub.cancelled_at = datetime.now(timezone.utc)
    else:
        sub.cancel_at_period_end = True
    record_audit(landlord_id, landlord_id, "subscription_cancel_" + ("immediate" if immediate else "at_period_end"),
                 "subscription", sub.id, {})
    db.session.commit()
    return jsonify({"subscription": _sub_dict(sub)}), 200


@billing_bp.post("/subscription/reactivate")
@jwt_required()
def reactivate_subscription():
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    sub = get_or_create_subscription(landlord_id)
    was_cancelled = sub.status == "cancelled" or sub.cancel_at_period_end
    sub.cancel_at_period_end = False
    sub.cancelled_at = None
    ever_paid = SubscriptionInvoice.query.filter_by(
        subscription_id=sub.id, status="paid").first() is not None
    if sub.status == "cancelled" or not ever_paid:
        sub.status = "trial"
        sub.trial_ends_at = datetime.now(timezone.utc) + timedelta(days=14)
        sub.current_period_end = sub.trial_ends_at
    else:
        sub.status = "past_due"
    record_audit(landlord_id, landlord_id, "subscription_reactivate",
                 "subscription", sub.id, {"was_cancelled": bool(was_cancelled), "ever_paid": ever_paid})
    db.session.commit()
    return jsonify({"subscription": _sub_dict(sub)}), 200
