import hashlib
import json
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import selectinload

from extensions import db
from pagination import page_fields, paginate
from authorization import get_current_landlord_id
from models import (
    Charge,
    Invoice,
    Lease,
    Payment,
    PaymentAllocation,
    PaymentAllocationRequest,
    Property,
    Receipt,
    Tenant,
    Unit,
    User,
)


payments_bp = Blueprint("payments", __name__, url_prefix="/api/payments")
ZERO = Decimal("0.00")
MAX_AMOUNT = Decimal("9999999999.99")
PAYMENT_METHODS = {"cash", "bank_transfer", "M-pesa", "other"}


def _parse_amount(value, field, *, allow_zero=False):
    if value is None or isinstance(value, bool):
        return None, f"{field} must be a valid amount."
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None, f"{field} must be a valid amount."
    if not amount.is_finite() or amount < 0 or (not allow_zero and amount == 0):
        qualifier = "non-negative" if allow_zero else "positive"
        return None, f"{field} must be a finite, {qualifier} amount."
    if amount.as_tuple().exponent < -2:
        return None, f"{field} cannot have more than two decimal places."
    if amount > MAX_AMOUNT:
        return None, f"{field} is too large."
    return amount, None


def _amount_sum(values):
    return sum((Decimal(value) for value in values), ZERO)


def _allocation_request_hash(requested_by_charge):
    normalized = [
        {
            "charge_id": charge_id,
            "amount": format(amount, ".2f"),
        }
        for charge_id, amount in sorted(requested_by_charge.items())
    ]
    payload = json.dumps(normalized, separators=(",", ":"), sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _tenant_to_dict(tenant):
    return {"id": tenant.id, "full_name": tenant.full_name}


def _payment_to_dict(payment):
    allocated = _amount_sum(
        allocation.amount for allocation in payment.allocations
    )
    return {
        "id": payment.id,
        "tenant_id": payment.tenant_id,
        "amount": str(payment.amount),
        "currency": payment.currency,
        "method": payment.method,
        "reference": payment.reference,
        "received_at": payment.received_at.isoformat(),
        "allocated_amount": str(allocated),
        "unallocated_amount": str(Decimal(payment.amount) - allocated),
        "allocations": [
            {
                "charge_id": allocation.charge_id,
                "amount": str(allocation.amount),
                "charge_category": allocation.charge.category,
                "charge_description": allocation.charge.description,
                "invoice_id": allocation.charge.invoice_id,
                "invoice_period_start": allocation.charge.invoice.period_start.isoformat(),
                "invoice_period_end": allocation.charge.invoice.period_end.isoformat(),
            }
            for allocation in sorted(
                payment.allocations,
                key=lambda allocation: allocation.charge_id,
            )
        ],
        "receipt": _receipt_to_dict(payment.receipt) if payment.receipt else None,
    }


def _receipt_to_dict(receipt):
    return {
        "id": receipt.id,
        "receipt_number": receipt.receipt_number,
        "recipient_name": receipt.recipient_name,
        "amount": str(receipt.amount),
        "currency": receipt.currency,
        "issued_at": receipt.issued_at.isoformat(),
    }


def _payment_history_options():
    return (
        selectinload(Payment.tenant),
        selectinload(Payment.receipt),
        selectinload(Payment.allocations)
        .selectinload(PaymentAllocation.charge)
        .selectinload(Charge.invoice),
    )


def _payment_history_dict(payment):
    return {
        **_payment_to_dict(payment),
        "tenant": _tenant_to_dict(payment.tenant),
    }


def _charge_balance(charge):
    paid = _amount_sum(
        allocation.amount for allocation in charge.allocations
    )
    return paid, Decimal(charge.amount) - paid


def _charge_access_query(landlord_id, tenant_id, charge_ids):
    return (
        Charge.query
        .join(Invoice, Charge.invoice_id == Invoice.id)
        .join(Lease, Invoice.lease_id == Lease.id)
        .join(Unit, Lease.unit_id == Unit.id)
        .join(Property, Unit.property_id == Property.id)
        .join(Tenant, Lease.tenant_id == Tenant.id)
        .filter(
            Charge.id.in_(charge_ids),
            Lease.tenant_id == tenant_id,
            Property.owner_id == landlord_id,
            Tenant.owner_id == landlord_id,
            Invoice.status == "issued",
        )
        .order_by(Charge.id)
        .with_for_update()
    )


@payments_bp.post("")
@jwt_required()
def record_payment():
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be valid JSON."}), 400

    tenant_id = data.get("tenant_id")
    if isinstance(tenant_id, bool) or not isinstance(tenant_id, int) or tenant_id <= 0:
        return jsonify({"error": "A valid tenant_id is required."}), 400
    tenant = Tenant.query.filter_by(id=tenant_id, owner_id=landlord_id).first()
    if tenant is None:
        return jsonify({"error": "Tenant not found."}), 404

    amount, error = _parse_amount(data.get("amount"), "amount")
    if error:
        return jsonify({"error": error}), 400

    method = data.get("method")
    if not isinstance(method, str) or method not in PAYMENT_METHODS:
        return jsonify({"error": "method must be cash, bank_transfer, M-pesa, or other."}), 400

    currency = data.get("currency", "KES")
    if not isinstance(currency, str) or len(currency) != 3:
        return jsonify({"error": "currency must contain exactly three characters."}), 400
    currency = currency.upper()
    if currency != "KES":
        return jsonify({"error": "Only KES payments are supported."}), 400

    reference = data.get("reference")
    if reference is not None:
        if not isinstance(reference, str) or len(reference) > 100:
            return jsonify({"error": "reference must be a string of at most 100 characters."}), 400
        reference = reference.strip() or None

    # Idempotency (M1): an optional Idempotency-Key header replays the
    # original payment instead of double-counting cash on retry; a
    # reference matching an already Daraja-posted TransID for this
    # tenant likewise returns that existing payment.
    idempotency_key = request.headers.get("Idempotency-Key", "").strip() or None
    if idempotency_key is not None and (
        len(idempotency_key) > 128
        or any(ord(c) < 33 or ord(c) > 126 for c in idempotency_key)
    ):
        return jsonify({
            "error": "Idempotency-Key must be at most 128 visible ASCII characters."
        }), 400

    def _existing_payment():
        if idempotency_key:
            found = Payment.query.filter_by(
                tenant_id=tenant.id, idempotency_key=idempotency_key).first()
            if found is not None:
                return found
        if reference:
            found = Payment.query.filter_by(
                tenant_id=tenant.id, reference=reference).first()
            # Only Daraja-origin payments (TransID references) dedupe:
            # free-form manual references may legitimately repeat.
            if found is not None and (found.idempotency_key or "").startswith("mpesa"):
                return found
        return None

    existing = _existing_payment()
    if existing is not None:
        return jsonify({
            "message": "Payment recorded successfully.",
            "payment": _payment_to_dict(existing),
        }), 200

    # Optional received_at (M4.1): ISO date/datetime the cash was
    # actually received; defaults to recording time. Future rejected.
    received_at = None
    if data.get("received_at") is not None:
        from datetime import datetime as _dt, timezone as _tz
        from zoneinfo import ZoneInfo as _ZI
        raw_received = data["received_at"]
        if not isinstance(raw_received, str) or not raw_received.strip():
            return jsonify({"error": "received_at must be an ISO date or datetime."}), 400
        raw_received = raw_received.strip()
        nairobi = _ZI("Africa/Nairobi")
        try:
            if "T" in raw_received:
                parsed = _dt.fromisoformat(raw_received.replace("Z", "+00:00"))
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=nairobi)
            else:
                from datetime import date as _date_cls
                parsed = _dt.combine(_date_cls.fromisoformat(raw_received), _dt.min.time(), tzinfo=nairobi)
        except ValueError:
            return jsonify({"error": "received_at must be an ISO date or datetime."}), 400
        if parsed > _dt.now(nairobi):
            return jsonify({"error": "received_at cannot be in the future."}), 400
        received_at = parsed.astimezone(_tz.utc)

    payment = Payment(
        tenant_id=tenant.id,
        amount=amount,
        currency=currency,
        method=method,
        reference=reference,
        idempotency_key=idempotency_key,
        **({"received_at": received_at} if received_at is not None else {}),
    )
    receipt = Receipt(
        receipt_number=f"NF-{uuid4().hex.upper()}",
        recipient_name=tenant.full_name,
        amount=amount,
        currency=currency,
    )
    payment.receipt = receipt

    try:
        db.session.add(payment)
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        existing = _existing_payment()
        if existing is not None:
            return jsonify({
                "message": "Payment recorded successfully.",
                "payment": _payment_to_dict(existing),
            }), 200
        current_app.logger.exception("Payment recording failed")
        return jsonify({"error": "Unable to record payment right now."}), 500
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Payment recording failed")
        return jsonify({"error": "Unable to record payment right now."}), 500

    return jsonify({
        "message": "Payment recorded successfully.",
        "payment": _payment_to_dict(payment),
    }), 201


@payments_bp.post("/<int:payment_id>/allocations")
@jwt_required()
def allocate_payment(payment_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403

    payment = (
        Payment.query
        .join(Tenant, Payment.tenant_id == Tenant.id)
        .filter(
            Payment.id == payment_id,
            Tenant.owner_id == landlord_id,
        )
        .with_for_update()
        .first()
    )
    if payment is None:
        return jsonify({"error": "Payment not found."}), 404
    if payment.currency != "KES":
        return jsonify({"error": "Only KES payments can be allocated."}), 409

    idempotency_key = request.headers.get("Idempotency-Key", "").strip()
    if (
        not idempotency_key
        or len(idempotency_key) > 128
        or any(ord(character) < 33 or ord(character) > 126 for character in idempotency_key)
    ):
        return jsonify({
            "error": "A valid Idempotency-Key header of at most 128 visible ASCII characters is required."
        }), 400

    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("allocations"), list):
        return jsonify({"error": "allocations must be a list."}), 400
    requested = data["allocations"]
    if not requested:
        return jsonify({"error": "At least one allocation is required."}), 400

    requested_by_charge = {}
    for index, item in enumerate(requested):
        field = f"allocations[{index}]"
        if not isinstance(item, dict):
            return jsonify({"error": f"{field} must be an object."}), 400
        charge_id = item.get("charge_id")
        if isinstance(charge_id, bool) or not isinstance(charge_id, int) or charge_id <= 0:
            return jsonify({"error": f"{field}.charge_id must be a positive integer."}), 400
        if charge_id in requested_by_charge:
            return jsonify({"error": "A charge can appear only once per allocation request."}), 400
        amount, error = _parse_amount(item.get("amount"), f"{field}.amount")
        if error:
            return jsonify({"error": error}), 400
        requested_by_charge[charge_id] = amount

    request_hash = _allocation_request_hash(requested_by_charge)
    previous_request = PaymentAllocationRequest.query.filter_by(
        payment_id=payment.id,
        idempotency_key=idempotency_key,
    ).first()
    if previous_request is not None:
        if previous_request.request_hash != request_hash:
            return jsonify({
                "error": "Idempotency-Key has already been used with different allocation data."
            }), 409
        return jsonify(previous_request.response_payload), 200

    charges = _charge_access_query(
        landlord_id,
        payment.tenant_id,
        list(requested_by_charge),
    ).all()
    charges_by_id = {charge.id: charge for charge in charges}
    if set(charges_by_id) != set(requested_by_charge):
        return jsonify({"error": "One or more charges were not found for this tenant."}), 404

    current_allocated = db.session.query(
        func.coalesce(func.sum(PaymentAllocation.amount), 0)
    ).filter(PaymentAllocation.payment_id == payment.id).scalar()
    current_allocated = Decimal(current_allocated or 0)
    requested_total = _amount_sum(requested_by_charge.values())
    if current_allocated + requested_total > Decimal(payment.amount):
        return jsonify({"error": "Allocations cannot exceed the amount paid."}), 409

    balances_after = {}
    for charge_id, amount in requested_by_charge.items():
        charge = charges_by_id[charge_id]
        paid_on_charge, outstanding = _charge_balance(charge)
        if amount > outstanding:
            return jsonify({
                "error": f"Allocation exceeds the remaining balance for charge {charge_id}.",
                "outstanding_balance": str(outstanding),
            }), 409
        balances_after[charge_id] = (paid_on_charge + amount, outstanding - amount)

    try:
        for charge_id, amount in requested_by_charge.items():
            existing = PaymentAllocation.query.filter_by(
                payment_id=payment.id,
                charge_id=charge_id,
            ).first()
            if existing is None:
                db.session.add(PaymentAllocation(
                    payment_id=payment.id,
                    charge_id=charge_id,
                    amount=amount,
                ))
            else:
                existing.amount = Decimal(existing.amount) + amount
        db.session.flush()
        db.session.expire(payment, ["allocations"])
        response_payload = {
            "message": "Payment allocated successfully.",
            "payment": _payment_to_dict(payment),
            "charge_balances": [
                {
                    "charge_id": charge_id,
                    "paid_amount": str(balances_after[charge_id][0]),
                    "outstanding_balance": str(balances_after[charge_id][1]),
                }
                for charge_id in requested_by_charge
            ],
        }
        db.session.add(PaymentAllocationRequest(
            payment_id=payment.id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            response_payload=response_payload,
        ))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "The allocation conflicts with an existing payment allocation."}), 409
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.exception("Payment allocation failed")
        return jsonify({"error": "Unable to allocate payment right now."}), 500

    return jsonify(response_payload), 200


@payments_bp.get("")
@jwt_required()
def list_payments():
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({
            "error": "An authenticated landlord account is required."
        }), 403

    query = (
        Payment.query
        .join(Tenant, Payment.tenant_id == Tenant.id)
        .filter(Tenant.owner_id == landlord_id)
        .order_by(Payment.received_at.desc(), Payment.id.desc())
        .options(*_payment_history_options())
    )
    payments, total, page, per_page = paginate(query, request.args)

    return jsonify({
        "payments": [_payment_history_dict(payment) for payment in payments],
        **page_fields(total, page, per_page),
    }), 200


@payments_bp.get("/<int:payment_id>")
@jwt_required()
def get_payment(payment_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({
            "error": "An authenticated landlord account is required."
        }), 403

    payment = (
        Payment.query
        .join(Tenant, Payment.tenant_id == Tenant.id)
        .filter(
            Payment.id == payment_id,
            Tenant.owner_id == landlord_id,
        )
        .options(*_payment_history_options())
        .first()
    )

    if payment is None:
        return jsonify({"error": "Payment not found."}), 404

    return jsonify({
        "payment": _payment_history_dict(payment)
    }), 200


@payments_bp.get("/<int:payment_id>/receipt")
@jwt_required()
def get_payment_receipt(payment_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({
            "error": "An authenticated landlord account is required."
        }), 403

    payment = (
        Payment.query
        .join(Tenant, Payment.tenant_id == Tenant.id)
        .filter(
            Payment.id == payment_id,
            Tenant.owner_id == landlord_id,
        )
        .options(*_payment_history_options())
        .first()
    )
    if payment is None or payment.receipt is None:
        return jsonify({"error": "Receipt not found."}), 404

    payment_details = _payment_history_dict(payment)
    payment_details.pop("receipt", None)
    return jsonify({
        "receipt": _receipt_to_dict(payment.receipt),
        "payment": payment_details,
    }), 200
