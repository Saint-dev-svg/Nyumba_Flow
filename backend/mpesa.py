import hashlib
import hmac
import ipaddress
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from uuid import uuid4

from flask import Blueprint, current_app, jsonify, request
from flask_jwt_extended import jwt_required
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from authorization import get_current_landlord_id
from extensions import db
from pagination import page_fields, paginate
from mpesa_registration import (
    DarajaRegistrationAuthenticationError,
    DarajaRegistrationConfigurationError,
    DarajaRegistrationRequestError,
    DarajaRegistrationResponseError,
    DarajaRegistrationTimeoutError,
    register_c2b_urls,
)
from models import (
    Charge,
    Invoice,
    Lease,
    MpesaCallbackTransaction,
    Payment,
    PaymentAllocation,
    PaymentAllocationRequest,
    Property,
    PropertyPayBillConfiguration,
    Receipt,
    Unit,
    record_audit,
)


mpesa_bp = Blueprint("mpesa", __name__)
MAX_AMOUNT = Decimal("9999999999.99")
KENYA_TIMEZONE = timezone(timedelta(hours=3))


def _owned_property(property_id, landlord_id, *, lock=False):
    query = Property.query.filter_by(id=property_id, owner_id=landlord_id)
    if lock:
        query = query.with_for_update()
    return query.first()


def _configuration_dict(configuration):
    return {
        "id": configuration.id,
        "property_id": configuration.property_id,
        "business_shortcode": configuration.business_shortcode,
        "account_reference_type": configuration.account_reference_type,
        "is_active": configuration.is_active,
        "created_at": configuration.created_at.isoformat(),
        "updated_at": configuration.updated_at.isoformat(),
        "confirmation_callback_path": (
            f"/api/integrations/daraja/c2b/"
            f"{configuration.id}/confirmation"
        ),
        "validation_callback_path": (
            f"/api/integrations/daraja/c2b/"
            f"{configuration.id}/validation"
        ),
    }


def _transaction_dict(transaction):
    return {
        "id": transaction.id,
        "provider": transaction.provider,
        "provider_transaction_id": transaction.provider_transaction_id,
        "business_shortcode": transaction.business_shortcode,
        "account_reference": transaction.account_reference,
        "amount": (
            str(transaction.amount) if transaction.amount is not None else None
        ),
        "currency": transaction.currency,
        "provider_transaction_at": (
            transaction.provider_transaction_at.isoformat()
            if transaction.provider_transaction_at
            else None
        ),
        "processing_status": transaction.processing_status,
        "verification_status": getattr(transaction, "verification_status", "unverified"),
        "payment_id": transaction.payment_id,
        "audit_action": transaction.audit_action,
        "property_id": transaction.property_id,
        "property_name": (
            transaction.property.name if transaction.property else None
        ),
        "unit_id": transaction.unit_id,
        "unit_number": (
            transaction.unit.unit_number if transaction.unit else None
        ),
        "lease_id": transaction.lease_id,
        "exception_reason": transaction.exception_reason,
        "metadata": transaction.provider_metadata,
        "received_at": transaction.received_at.isoformat(),
        "updated_at": transaction.updated_at.isoformat(),
        "processed_at": (
            transaction.processed_at.isoformat()
            if transaction.processed_at
            else None
        ),
    }


def _provider_text(value, field, max_length, errors, *, numeric_only=False):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        errors.append(f"{field} is missing or invalid.")
        return None
    result = str(value).strip()
    if not result:
        errors.append(f"{field} is missing or invalid.")
        return None
    if len(result) > max_length:
        errors.append(f"{field} exceeds the supported length.")
        return None
    if numeric_only and not all("0" <= character <= "9" for character in result):
        errors.append(f"{field} must contain digits only.")
    return result


def _provider_amount(value, errors):
    if isinstance(value, bool) or value is None:
        errors.append("Transaction amount is missing or invalid.")
        return None
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        errors.append("Transaction amount is missing or invalid.")
        return None
    if not amount.is_finite() or amount <= 0 or amount > MAX_AMOUNT:
        errors.append("Transaction amount is outside the supported range.")
        return None
    try:
        amount_with_two_decimals = amount.quantize(Decimal("0.01"))
    except InvalidOperation:
        errors.append("Transaction amount has unsupported precision.")
        return None
    if amount != amount_with_two_decimals:
        errors.append("Transaction amount has more than two decimal places.")
        return None
    return amount


def _provider_timestamp(value, errors):
    if isinstance(value, int) and not isinstance(value, bool):
        value = str(value)
    if (
        not isinstance(value, str)
        or len(value) != 14
        or not all("0" <= character <= "9" for character in value)
    ):
        errors.append("Transaction timestamp is missing or invalid.")
        return None
    try:
        return datetime.strptime(value, "%Y%m%d%H%M%S").replace(
            tzinfo=KENYA_TIMEZONE
        )
    except ValueError:
        errors.append("Transaction timestamp is missing or invalid.")
        return None


def _callback_metadata(payload):
    if not isinstance(payload, dict):
        return None
    allowed_fields = ("TransactionType", "InvoiceNumber", "ThirdPartyTransID")
    values = {}
    for field in allowed_fields:
        value = payload.get(field)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            text_value = str(value).strip()
            if text_value:
                values[field] = text_value[:100]
    return values or None


def _callback_payload():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return None
    body = payload.get("Body")
    if isinstance(body, dict):
        stk_callback = body.get("stkCallback")
        if isinstance(stk_callback, dict):
            return None
        c2b = body.get("C2BPaymentConfirmation")
        if isinstance(c2b, dict):
            return c2b
    return payload


def _same_transaction(existing, incoming):
    immutable_fields = (
        ("provider_transaction_id", incoming["transaction_id"]),
        ("business_shortcode", incoming["shortcode"]),
        ("amount", incoming["amount"]),
        ("account_reference", incoming["reference"]),
        ("provider_transaction_at", incoming["provider_timestamp"]),
        ("currency", incoming["currency"]),
    )
    return all(
        getattr(existing, field) == value
        for field, value in immutable_fields
    )


def paybill_account_reference(unit):
    """Stable per-lease PayBill reference printed on invoices/statements: the unit number."""
    return unit.unit_number if unit else None


def _parse_ip_list(raw):
    """Parse a comma-separated IP list; return None if any entry is malformed."""
    addresses = []
    for part in str(raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        try:
            addresses.append(ipaddress.ip_address(part))
        except ValueError:
            return None
    return addresses


def _platform_amount(value):
    """Strict positive Decimal amount for platform callbacks (M7)."""
    errors = []
    amount = _provider_amount(value, errors)
    if errors or amount is None:
        raise ValueError("invalid amount")
    return amount


def _callback_is_verified():
    """Verify a Daraja callback source.

    Factors (AND semantics when both are configured):
    - IP allowlist: the client IP must be allowlisted. The client IP is
      the immediate peer, UNLESS that peer is an explicitly trusted proxy
      (DARAJA_TRUSTED_PROXY_IPS), in which case the LAST X-Forwarded-For
      entry (appended by our nginx, frontend/nginx.conf) is the client.
      Client-supplied earlier hops are never trusted. Malformed
      addresses anywhere fail closed.
    - Shared secret header, compared in constant time.
    With neither factor configured, only the (test-only) explicit
    MPESA_ALLOW_UNVERIFIED_CALLBACKS escape hatch applies.
    """
    allowlist = _parse_ip_list(current_app.config.get("DARAJA_CALLBACK_IP_ALLOWLIST"))
    trusted_proxies = _parse_ip_list(current_app.config.get("DARAJA_TRUSTED_PROXY_IPS"))
    secret = current_app.config.get("DARAJA_CALLBACK_SHARED_SECRET") or current_app.config.get("MPESA_CALLBACK_SHARED_SECRET")
    if allowlist is None or trusted_proxies is None:
        return False  # malformed server configuration: fail closed
    if not allowlist and not secret:
        return bool(current_app.config.get("MPESA_ALLOW_UNVERIFIED_CALLBACKS", False))
    if allowlist:
        try:
            remote = ipaddress.ip_address(request.remote_addr or "")
        except ValueError:
            return False
        client_ip = remote
        if remote in trusted_proxies:
            forwarded_header = request.headers.get("X-Forwarded-For") or ""
            if forwarded_header.strip():
                forwarded = _parse_ip_list(forwarded_header)
                if forwarded is None:
                    return False  # malformed forwarded chain: fail closed
                client_ip = forwarded[-1]  # last hop appended by trusted proxy
        if client_ip not in allowlist:
            return False
    if secret:
        provided = request.headers.get("X-Daraja-Callback-Secret", "")
        if not hmac.compare_digest(str(provided), str(secret)):
            return False
    return True


def _open_charges_for_lease(lease_id, *, lock=False):
    """Open (charge, balance) pairs oldest-first for a lease.

    With lock=True the charge rows are SELECT…FOR UPDATE locked in a
    stable order: a concurrent auto-post/review allocation against the
    same lease waits, then re-reads balances after the winner commits
    (M1 race fix — manual allocation already locked this way).
    """
    query = (
        Charge.query
        .join(Invoice, Charge.invoice_id == Invoice.id)
        .filter(Invoice.lease_id == lease_id, Invoice.status == "issued")
        .order_by(Invoice.period_start, Invoice.id, Charge.id)
    )
    if lock:
        query = query.with_for_update(of=Charge)
    result = []
    for charge in query.all():
        paid = sum((Decimal(a.amount) for a in charge.allocations), Decimal("0.00"))
        balance = Decimal(charge.amount) - paid
        if balance > 0:
            result.append((charge, balance))
    return result


def _create_payment_with_allocations(tenant_id, amount, reference, allocations, idempotency_key, audit=None, transaction=None):
    """allocations: list[(charge, Decimal)]. Creates Payment+Receipt+allocations+idempotency record in current session (caller commits)."""
    # tenant full name for receipt
    from models import Tenant
    tenant = db.session.get(Tenant, tenant_id)
    payment = Payment(tenant_id=tenant_id, amount=amount, currency="KES", method="M-pesa", reference=reference)
    payment.receipt = Receipt(receipt_number=f"NF-{uuid4().hex.upper()}", recipient_name=tenant.full_name, amount=amount, currency="KES")
    db.session.add(payment); db.session.flush()
    req_hash = hashlib.sha256(hashlib.sha256(reference.encode()).hexdigest().encode()).hexdigest()
    for charge, amt in allocations:
        db.session.add(PaymentAllocation(payment_id=payment.id, charge_id=charge.id, amount=amt))
    db.session.flush()
    db.session.add(PaymentAllocationRequest(payment_id=payment.id, idempotency_key=idempotency_key[:128], request_hash=req_hash, response_payload={"payment_id": payment.id, "reference": reference, "amount": str(amount)}))
    if transaction is not None:
        transaction.payment_id = payment.id
        transaction.processing_status = "posted"
        transaction.audit_action = audit or "auto_post_exact_match"
        transaction.processed_at = datetime.now(timezone.utc)
    return payment


def _persist_callback(configuration, payload, verified=None):
    errors = []
    if not isinstance(payload, dict):
        payload = {}
        errors.append("Callback body must be a JSON object.")

    transaction_id = _provider_text(
        payload.get("TransID"), "Provider transaction ID", 100, errors
    )
    shortcode = _provider_text(
        payload.get("BusinessShortCode"),
        "Receiving PayBill",
        20,
        errors,
        numeric_only=True,
    )
    reference = _provider_text(
        payload.get("BillRefNumber"), "Account reference", 100, errors
    )
    amount = _provider_amount(payload.get("TransAmount"), errors)
    provider_timestamp = _provider_timestamp(payload.get("TransTime"), errors)

    currency_value = payload.get("Currency", "KES")
    currency = None
    if isinstance(currency_value, str):
        normalized_currency = currency_value.strip().upper()
        if len(normalized_currency) == 3:
            currency = normalized_currency
        else:
            errors.append("Currency is missing or invalid.")
    else:
        errors.append("Currency is missing or invalid.")
    if currency is not None and currency != "KES":
        errors.append("Only KES transactions are supported.")

    property_obj = configuration.property
    unit = None
    lease = None
    if not configuration.is_active:
        errors.append("The receiving PayBill configuration is inactive.")
    if shortcode is not None and shortcode != configuration.business_shortcode:
        errors.append("Callback PayBill does not match this configured channel.")

    if (
        transaction_id is not None
        and shortcode == configuration.business_shortcode
        and reference
        and reference.strip()
        and len(reference) <= 100
    ):
        unit = Unit.query.filter_by(
            property_id=configuration.property_id,
            unit_number=reference,
        ).first()
        if unit is None:
            errors.append("Account reference does not match a unit in this property.")
        elif not unit.is_active:
            errors.append("The referenced unit is inactive.")
        else:
            active_leases = Lease.query.filter_by(
                unit_id=unit.id,
                is_active=True,
            ).all()
            if len(active_leases) == 1:
                lease = active_leases[0]
            elif not active_leases:
                errors.append("No active lease exists for the referenced unit.")
            else:
                errors.append("Multiple active leases exist for the referenced unit.")

    if verified is None:
        verified = _callback_is_verified()
    if not verified:
        errors.append("Callback source is not verified.")
    transaction = MpesaCallbackTransaction(
        paybill_configuration_id=configuration.id,
        provider="safaricom",
        provider_transaction_id=transaction_id,
        business_shortcode=shortcode,
        account_reference=reference,
        amount=amount,
        currency=currency,
        provider_transaction_at=provider_timestamp,
        provider_metadata=_callback_metadata(payload),
        processing_status="exception",
        verification_status="verified" if verified else "unverified",
        property_id=property_obj.id,
        unit_id=unit.id if unit else None,
        lease_id=lease.id if lease else None,
        exception_reason=" ".join(dict.fromkeys(errors)) or None,
    )
    db.session.add(transaction)
    try:
        db.session.flush()
        if not errors:
            open_charges = _open_charges_for_lease(lease.id, lock=True)
            total_open = sum((b for _, b in open_charges), Decimal("0.00"))
            if open_charges and total_open == amount:
                _create_payment_with_allocations(lease.tenant_id, amount, transaction_id, open_charges, f"mpesa:{transaction_id}", transaction=transaction)
                transaction.processing_status = "posted"
            else:
                transaction.processing_status = "review"
                transaction.exception_reason = "Amount does not exactly match total open balance; landlord review required." if lease else None
        db.session.commit()
        return transaction, "created"
    except IntegrityError:
        db.session.rollback()
        if transaction_id:
            existing = MpesaCallbackTransaction.query.filter_by(
                provider="safaricom",
                provider_transaction_id=transaction_id,
            ).first()
            if existing is not None:
                if _same_transaction(
                    existing,
                    {
                        "transaction_id": transaction_id,
                        "shortcode": shortcode,
                        "amount": amount,
                        "reference": reference,
                        "provider_timestamp": provider_timestamp,
                        "currency": currency,
                    },
                ):
                    return existing, "duplicate"
                return existing, "conflict"
        raise


@mpesa_bp.get("/api/properties/<int:property_id>/mpesa-paybill")
@jwt_required()
def get_paybill_configuration(property_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    if _owned_property(property_id, landlord_id) is None:
        return jsonify({"error": "Property not found."}), 404

    configurations = (
        PropertyPayBillConfiguration.query
        .filter_by(property_id=property_id)
        .order_by(PropertyPayBillConfiguration.created_at.desc())
        .all()
    )
    return jsonify({
        "configurations": [
            _configuration_dict(configuration)
            for configuration in configurations
        ],
    }), 200


@mpesa_bp.post("/api/properties/<int:property_id>/mpesa-paybill")
@jwt_required()
def create_paybill_configuration(property_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    property_obj = _owned_property(property_id, landlord_id, lock=True)
    if property_obj is None:
        return jsonify({"error": "Property not found."}), 404

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be valid JSON."}), 400
    shortcode = data.get("business_shortcode")
    if not isinstance(shortcode, str):
        return jsonify({"error": "PayBill number must be a string."}), 400
    shortcode = shortcode.strip()
    if (
        not shortcode
        or len(shortcode) > 20
        or not all("0" <= character <= "9" for character in shortcode)
    ):
        return jsonify({
            "error": "PayBill number must contain 1 to 20 digits."
        }), 400

    existing = PropertyPayBillConfiguration.query.filter_by(
        business_shortcode=shortcode
    ).first()
    if existing is not None:
        if existing.property_id == property_id:
            return jsonify({
                "error": "This PayBill is already in this property's configuration history."
            }), 409
        return jsonify({
            "error": "This PayBill is already associated with another property."
        }), 409

    PropertyPayBillConfiguration.query.filter_by(
        property_id=property_id,
        is_active=True,
    ).update({"is_active": False}, synchronize_session=False)
    configuration = PropertyPayBillConfiguration(
        property_id=property_id,
        business_shortcode=shortcode,
        account_reference_type="unit_number",
        is_active=True,
    )
    db.session.add(configuration)
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({
            "error": "The PayBill configuration conflicts with an existing channel."
        }), 409

    return jsonify({
        "configuration": _configuration_dict(configuration),
    }), 201


@mpesa_bp.patch(
    "/api/properties/<int:property_id>/mpesa-paybill/<int:configuration_id>"
)
@jwt_required()
def update_paybill_configuration(property_id, configuration_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    property_obj = _owned_property(property_id, landlord_id, lock=True)
    if property_obj is None:
        return jsonify({"error": "Property not found."}), 404

    configuration = PropertyPayBillConfiguration.query.filter_by(
        id=configuration_id,
        property_id=property_id,
    ).first()
    if configuration is None:
        return jsonify({"error": "PayBill configuration not found."}), 404
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("is_active"), bool):
        return jsonify({"error": "is_active must be a boolean."}), 400

    if data["is_active"]:
        PropertyPayBillConfiguration.query.filter(
            PropertyPayBillConfiguration.property_id == property_id,
            PropertyPayBillConfiguration.id != configuration_id,
            PropertyPayBillConfiguration.is_active.is_(True),
        ).update({"is_active": False}, synchronize_session=False)
    configuration.is_active = data["is_active"]
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({"error": "Unable to update this PayBill configuration."}), 409

    return jsonify({
        "configuration": _configuration_dict(configuration),
    }), 200


@mpesa_bp.post(
    "/api/properties/<int:property_id>/mpesa-paybill/"
    "<int:configuration_id>/register-url"
)
@jwt_required()
def register_paybill_urls(property_id, configuration_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403

    configuration = (
        PropertyPayBillConfiguration.query
        .join(Property)
        .filter(
            PropertyPayBillConfiguration.id == configuration_id,
            PropertyPayBillConfiguration.property_id == property_id,
            Property.owner_id == landlord_id,
        )
        .first()
    )
    if configuration is None:
        return jsonify({"error": "PayBill configuration not found."}), 404
    if not configuration.is_active:
        return jsonify({"error": "Inactive PayBill configurations cannot be registered."}), 409

    try:
        result = register_c2b_urls(configuration)
    except DarajaRegistrationConfigurationError as error:
        return jsonify({"success": False, "error": str(error)}), 400
    except DarajaRegistrationAuthenticationError as error:
        return jsonify({"success": False, "error": str(error)}), 502
    except DarajaRegistrationTimeoutError as error:
        return jsonify({"success": False, "error": str(error)}), 504
    except DarajaRegistrationRequestError as error:
        return jsonify({
            "success": False,
            "error": str(error),
            "provider_http_status": error.provider_http_status,
            "provider_error_code": error.provider_error_code,
            "provider_message": error.provider_message,
            "provider_request_id": error.provider_request_id,
        }), 502
    except DarajaRegistrationResponseError as error:
        return jsonify({"success": False, "error": str(error)}), 502

    return jsonify(result), 200 if result["success"] else 502


@mpesa_bp.post(
    "/api/integrations/daraja/c2b/<int:configuration_id>/validation"
)
def daraja_c2b_validation(configuration_id):
    if not _callback_is_verified():
        return jsonify({"ResultCode": 1, "ResultDesc": "Unverified callback source"}), 403
    configuration = db.session.get(
        PropertyPayBillConfiguration, configuration_id
    )
    if configuration is None:
        return jsonify({"ResultCode": 1, "ResultDesc": "Unknown configuration"}), 404
    if not configuration.is_active:
        return jsonify({
            "ResultCode": 1,
            "ResultDesc": "Inactive configuration",
        }), 200
    # Validation does not verify a payment or post financial records.
    return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200


@mpesa_bp.post(
    "/api/integrations/daraja/c2b/<int:configuration_id>/confirmation"
)
def daraja_c2b_confirmation(configuration_id):
    if not _callback_is_verified():
        return jsonify({"ResultCode": 1, "ResultDesc": "Unverified callback source"}), 403
    configuration = db.session.get(
        PropertyPayBillConfiguration, configuration_id
    )
    if configuration is None:
        return jsonify({"ResultCode": 1, "ResultDesc": "Unknown configuration"}), 404
    payload = _callback_payload()
    try:
        _, persistence_result = _persist_callback(configuration, payload, verified=True)
    except SQLAlchemyError:
        db.session.rollback()
        current_app.logger.error("Unable to persist a Daraja callback inbox entry.")
        return jsonify({
            "ResultCode": 1,
            "ResultDesc": "Temporary processing error",
        }), 500

    if persistence_result == "conflict":
        current_app.logger.warning(
            "Conflicting duplicate Daraja transaction callback received."
        )
        return jsonify({
            "ResultCode": 1,
            "ResultDesc": "Conflicting duplicate transaction",
        }), 200

    return jsonify({"ResultCode": 0, "ResultDesc": "Accepted"}), 200


def _owned_transaction(transaction_id, landlord_id, *, lock=False):
    query = (MpesaCallbackTransaction.query.join(PropertyPayBillConfiguration, MpesaCallbackTransaction.paybill_configuration_id == PropertyPayBillConfiguration.id)
        .filter(MpesaCallbackTransaction.id == transaction_id, PropertyPayBillConfiguration.property.has(owner_id=landlord_id)))
    if lock:
        query = query.with_for_update(of=MpesaCallbackTransaction)
    return query.first()


@mpesa_bp.post("/api/mpesa/transactions/<int:transaction_id>/allocate")
@jwt_required()
def allocate_review_transaction(transaction_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    transaction = _owned_transaction(transaction_id, landlord_id, lock=True)
    if transaction is None:
        return jsonify({"error": "M-Pesa transaction not found."}), 404
    key = (request.headers.get("Idempotency-Key") or "").strip()
    if not key or len(key) > 128:
        return jsonify({"error": "A valid Idempotency-Key header is required."}), 400
    if transaction.processing_status == "posted":
        # Idempotent replay: same key that posted this transaction
        # returns its outcome instead of a 409.
        prior = PaymentAllocationRequest.query.filter_by(
            payment_id=transaction.payment_id,
            idempotency_key=f"mpesa-review:{transaction.id}:{key}",
        ).first() if transaction.payment_id else None
        if prior is not None:
            return jsonify({"transaction": _transaction_dict(transaction), "payment_id": transaction.payment_id}), 200
        return jsonify({"error": "Transaction already posted.", "transaction": _transaction_dict(transaction)}), 409
    if transaction.processing_status not in ("review", "exception") or not transaction.lease_id or transaction.amount is None:
        return jsonify({"error": "Transaction is not in the review queue."}), 409
    data = request.get_json(silent=True) or {}
    lease = db.session.get(Lease, transaction.lease_id)
    open_map = {c.id: (c, b) for c, b in _open_charges_for_lease(lease.id, lock=True)}
    requested = data.get("allocations")
    if requested is None:
        allocations = [(c, b) for c, b in open_map.values() if b <= Decimal(transaction.amount)]
        # greedy oldest-first up to amount
        allocations, remaining = [], Decimal(transaction.amount)
        for charge, bal in open_map.values():
            take = min(bal, remaining)
            if take > 0:
                allocations.append((charge, take)); remaining -= take
            if remaining <= 0: break
    else:
        if not isinstance(requested, list) or not requested:
            return jsonify({"error": "allocations must be a non-empty list."}), 400
        allocations = []
        seen_charge_ids = set()
        for item in requested:
            if not isinstance(item, dict) or item.get("charge_id") not in open_map:
                return jsonify({"error": "One or more charges were not found for this lease."}), 404
            if item["charge_id"] in seen_charge_ids:
                return jsonify({"error": "A charge can appear only once per allocation request."}), 400
            seen_charge_ids.add(item["charge_id"])
            try: amt = Decimal(str(item.get("amount")))
            except Exception: return jsonify({"error": "Invalid allocation amount."}), 400
            if not amt.is_finite() or amt.as_tuple().exponent < -2:
                return jsonify({"error": "Invalid allocation amount."}), 400
            if amt <= 0 or amt > open_map[item["charge_id"]][1]:
                return jsonify({"error": "Allocation exceeds charge balance."}), 409
            allocations.append((open_map[item["charge_id"]][0], amt))
    total = sum((a for _, a in allocations), Decimal("0.00"))
    if total <= 0 or total > Decimal(transaction.amount):
        return jsonify({"error": "Allocations must be positive and not exceed transaction amount."}), 409
    try:
        payment = _create_payment_with_allocations(lease.tenant_id, Decimal(transaction.amount), transaction.provider_transaction_id, allocations, f"mpesa-review:{transaction.id}:{key}", audit="landlord_review_allocate", transaction=transaction)
        record_audit(landlord_id, landlord_id, "mpesa_review_allocate", "mpesa_callback_transaction", transaction.id, {"payment_id": payment.id, "amount": str(transaction.amount)})
        db.session.commit()
    except IntegrityError:
        db.session.rollback(); return jsonify({"error": "Allocation conflicts with an existing posting."}), 409
    except SQLAlchemyError:
        db.session.rollback(); return jsonify({"error": "Unable to allocate transaction."}), 500
    return jsonify({"transaction": _transaction_dict(transaction), "payment_id": payment.id}), 200


@mpesa_bp.post("/api/mpesa/transactions/<int:transaction_id>/reject")
@jwt_required()
def reject_review_transaction(transaction_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    transaction = _owned_transaction(transaction_id, landlord_id, lock=True)
    if transaction is None:
        return jsonify({"error": "M-Pesa transaction not found."}), 404
    if transaction.processing_status not in ("review", "exception", "matched"):
        return jsonify({"error": "Transaction cannot be rejected in its current state."}), 409
    transaction.processing_status = "rejected"; transaction.audit_action = "landlord_review_reject"; transaction.processed_at = datetime.now(timezone.utc)
    record_audit(landlord_id, landlord_id, "mpesa_review_reject", "mpesa_callback_transaction", transaction.id, {"provider_transaction_id": transaction.provider_transaction_id})
    db.session.commit()
    return jsonify({"transaction": _transaction_dict(transaction)}), 200


@mpesa_bp.post("/api/mpesa/transactions/<int:transaction_id>/assign")
@jwt_required()
def assign_review_transaction(transaction_id):
    """Attach an exception-queue payment to a lease (recovery path, M1).

    Landlord assigns the correct lease (e.g. after a mistyped unit
    reference); the transaction moves to the review queue for
    allocation. Audited; posted/rejected transactions cannot move.
    """
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    transaction = _owned_transaction(transaction_id, landlord_id, lock=True)
    if transaction is None:
        return jsonify({"error": "M-Pesa transaction not found."}), 404
    if transaction.processing_status != "exception":
        return jsonify({"error": "Only exception transactions can be assigned."}), 409
    data = request.get_json(silent=True) or {}
    lease_id = data.get("lease_id")
    if isinstance(lease_id, bool) or not isinstance(lease_id, int) or lease_id <= 0:
        return jsonify({"error": "lease_id is required."}), 400
    lease = (
        Lease.query.join(Unit, Lease.unit_id == Unit.id)
        .join(Property, Unit.property_id == Property.id)
        .filter(Lease.id == lease_id, Property.owner_id == landlord_id).first()
    )
    if lease is None:
        return jsonify({"error": "Lease not found."}), 404
    unit = lease.unit
    transaction.lease_id = lease.id
    transaction.unit_id = unit.id
    transaction.property_id = unit.property_id
    transaction.audit_action = "landlord_assign_lease"
    record_audit(landlord_id, landlord_id, "mpesa_assign_lease",
                 "mpesa_callback_transaction", transaction.id,
                 {"lease_id": lease.id, "previous_exception": transaction.exception_reason})
    if transaction.amount is not None:
        transaction.processing_status = "review"
        transaction.exception_reason = None
    db.session.commit()
    return jsonify({"transaction": _transaction_dict(transaction)}), 200


@mpesa_bp.get("/api/mpesa/transactions")
@jwt_required()
def list_mpesa_transactions():
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403

    query = (
        MpesaCallbackTransaction.query
        .join(
            PropertyPayBillConfiguration,
            MpesaCallbackTransaction.paybill_configuration_id
            == PropertyPayBillConfiguration.id,
        )
        .filter(PropertyPayBillConfiguration.property.has(owner_id=landlord_id))
    )
    status = request.args.get("status")
    if status:
        if status not in {"received", "matched", "exception", "processed", "review", "posted", "rejected"}:
            return jsonify({"error": "Unsupported transaction status."}), 400
        query = query.filter_by(processing_status=status)

    query = query.order_by(
        MpesaCallbackTransaction.received_at.desc(),
        MpesaCallbackTransaction.id.desc(),
    )
    transactions, total, page, per_page = paginate(query, request.args)
    return jsonify({
        "transactions": [
            _transaction_dict(transaction)
            for transaction in transactions
        ],
        **page_fields(total, page, per_page),
    }), 200


@mpesa_bp.get("/api/mpesa/transactions/<int:transaction_id>")
@jwt_required()
def get_mpesa_transaction(transaction_id):
    landlord_id = get_current_landlord_id()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    transaction = (
        MpesaCallbackTransaction.query
        .join(
            PropertyPayBillConfiguration,
            MpesaCallbackTransaction.paybill_configuration_id
            == PropertyPayBillConfiguration.id,
        )
        .filter(
            MpesaCallbackTransaction.id == transaction_id,
            PropertyPayBillConfiguration.property.has(owner_id=landlord_id),
        )
        .first()
    )
    if transaction is None:
        return jsonify({"error": "M-Pesa transaction not found."}), 404
    return jsonify({"transaction": _transaction_dict(transaction)}), 200
