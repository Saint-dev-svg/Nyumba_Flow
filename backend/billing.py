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
from models import Property, Subscription, SubscriptionInvoice, Unit, record_audit

billing_bp = Blueprint("billing", __name__, url_prefix="/api/billing")


def _price():
    try:
        return Decimal(os.getenv("SUBSCRIPTION_PRICE_PER_UNIT_KES", "50"))
    except Exception:
        return Decimal("50")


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
    }


def _inv_dict(inv):
    return {
        "id": inv.id, "period_start": inv.period_start.isoformat(),
        "period_end": inv.period_end.isoformat(), "units_billed": inv.units_billed,
        "amount_due": str(inv.amount_due), "status": inv.status,
        "due_date": inv.due_date.isoformat(),
        "paid_at": inv.paid_at.isoformat() if inv.paid_at else None,
        "reference": inv.reference,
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
        return existing, False, None
    units = billable_units(landlord_id)
    amount = units * Decimal(sub.price_per_unit)
    inv = SubscriptionInvoice(
        subscription_id=sub.id, period_start=period_start, period_end=period_end,
        units_billed=units, amount_due=amount, status="open",
        due_date=period_end,
    )
    db.session.add(inv)
    try:
        db.session.commit()
    except Exception:
        # Concurrent generation (endpoint + scheduler): the unique
        # period constraint kept exactly one invoice — return it.
        db.session.rollback()
        existing = SubscriptionInvoice.query.filter_by(
            subscription_id=sub.id, period_start=period_start, period_end=period_end).first()
        if existing is None:
            raise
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


@billing_bp.post("/subscription/invoices/<int:invoice_id>/pay")
@jwt_required()
def pay_invoice(invoice_id):
    landlord_id = require_landlord_account()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    sub = get_or_create_subscription(landlord_id)
    inv = SubscriptionInvoice.query.filter_by(id=invoice_id, subscription_id=sub.id).first()
    if inv is None:
        return jsonify({"error": "Subscription invoice not found."}), 404
    if inv.status == "paid":
        return jsonify({"invoice": _inv_dict(inv)}), 200
    if inv.status == "void":
        return jsonify({"error": "Void subscription invoices cannot be paid."}), 409
    data = request.get_json(silent=True) or {}
    reference = data.get("reference") or None
    if reference:
        duplicate = SubscriptionInvoice.query.filter(
            SubscriptionInvoice.subscription_id == sub.id,
            SubscriptionInvoice.reference == reference,
            SubscriptionInvoice.id != inv.id,
        ).first()
        if duplicate is not None:
            return jsonify({"error": "This payment reference has already been used."}), 409
    try:
        amount = Decimal(str(data.get("amount")))
    except Exception:
        return jsonify({"error": "amount is required."}), 400
    if amount != Decimal(inv.amount_due):
        return jsonify({"error": "Payment must exactly match amount due.",
                        "amount_due": str(inv.amount_due)}), 409
    inv.status = "paid"
    inv.paid_at = datetime.now(timezone.utc)
    inv.reference = (data.get("reference") or None)
    sub.status = "active"
    # Paid through period end + grace anchor for authorization checks.
    sub.current_period_end = datetime.combine(
        inv.period_end, datetime.min.time(), tzinfo=timezone.utc) + timedelta(days=1)
    record_audit(landlord_id, landlord_id, "subscription_invoice_paid",
                 "subscription_invoice", inv.id,
                 {"amount": str(amount), "reference": inv.reference})
    db.session.commit()
    return jsonify({"invoice": _inv_dict(inv), "subscription": _sub_dict(sub)}), 200
