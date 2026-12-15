"""Platform Daraja C2B callbacks for NyumbaFlow's OWN PayBill (M7).

Separate blueprint (no url prefix) so routes live at
/api/integrations/daraja/platform/c2b/... — never under /api/billing
and never allocated to landlord rent invoices.
"""
import os
from datetime import datetime, timezone
from decimal import Decimal

from flask import Blueprint, jsonify

from extensions import db
from models import SubscriptionInvoice, SubscriptionPaymentCallback, record_audit
from mpesa import _callback_is_verified, _callback_metadata, _callback_payload, _platform_amount

platform_callbacks_bp = Blueprint("platform_callbacks", __name__)

def _platform_shortcode():
    return (os.getenv("PLATFORM_PAYBILL_SHORTCODE") or "").strip() or None


@platform_callbacks_bp.post("/api/integrations/daraja/platform/c2b/validation")
def platform_c2b_validation():
    if not _callback_is_verified():
        return jsonify({"ResultCode": 1, "ResultDesc": "Unverified callback source"}), 403
    if not _platform_shortcode():
        return jsonify({"ResultCode": 1, "ResultDesc": "Platform PayBill not configured"}), 200
    return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200


@platform_callbacks_bp.post("/api/integrations/daraja/platform/c2b/confirmation")
def platform_c2b_confirmation():
    if not _callback_is_verified():
        return jsonify({"ResultCode": 1, "ResultDesc": "Unverified callback source"}), 403
    shortcode = _platform_shortcode()
    if not shortcode:
        return jsonify({"ResultCode": 1, "ResultDesc": "Platform PayBill not configured"}), 200
    payload = _callback_payload() or {}
    txn_id = str(payload.get("TransID") or "").strip() or None
    account_ref = str(payload.get("BillRefNumber") or "").strip() or None
    body_shortcode = str(payload.get("BusinessShortCode") or "").strip() or None
    try:
        amount = _platform_amount(payload.get("TransAmount"))
    except Exception:
        amount = None

    def _record(status, invoice_id=None, reason=None):
        record = SubscriptionPaymentCallback(
            provider="safaricom", provider_transaction_id=txn_id,
            business_shortcode=body_shortcode, account_reference=account_ref,
            amount=amount, subscription_invoice_id=invoice_id, status=status,
            exception_reason=reason, provider_metadata=_callback_metadata(payload),
            processed_at=datetime.now(timezone.utc) if status == "processed" else None,
        )
        db.session.add(record)
        db.session.commit()
        return record

    if not txn_id or amount is None or body_shortcode != shortcode:
        if txn_id and SubscriptionPaymentCallback.query.filter_by(
                provider_transaction_id=txn_id).first() is None:
            _record("exception", reason="Malformed callback or shortcode mismatch.")
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200

    existing = SubscriptionPaymentCallback.query.filter_by(
        provider_transaction_id=txn_id).first()
    if existing is not None:
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200  # replay: no re-processing

    inv = None
    for candidate in SubscriptionInvoice.query.filter_by(payment_code=account_ref).all() if account_ref else []:
        inv = candidate
        break
    if inv is None:
        _record("exception", reason="Unknown payment code.")
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200
    if Decimal(amount) != Decimal(inv.amount_due):
        _record("exception", inv.id, "Amount does not match invoice amount due.")
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200
    if inv.status == "paid" and inv.payment_method == "manual_reconciliation":
        # Late genuine callback for a manually reconciled invoice: link
        # it, do not double-count or upgrade verification status.
        record = _record("processed", inv.id, "Linked to manually reconciled invoice; no double activation.")
        record_audit(inv.subscription.landlord_id, inv.subscription.landlord_id,
                     "subscription_callback_linked_manual", "subscription_invoice", inv.id,
                     {"provider_transaction_id": txn_id})
        db.session.commit()
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200
    if inv.status != "open":
        _record("exception", inv.id, f"Invoice is {inv.status}, not open.")
        return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200
    _record("matched", inv.id)
    return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200
