"""Phase 2.7 operations: deposits, expenses, maintenance, vacancies, exports."""
import csv
import io
from datetime import date as _date_cls, datetime, timezone
from zoneinfo import ZoneInfo
from decimal import Decimal, InvalidOperation

from flask import Blueprint, jsonify, request, Response
from flask_jwt_extended import jwt_required

from authorization import get_current_landlord_id
from extensions import db
from pagination import page_fields, paginate
from mailer import send_email
from models import (
    Charge, Deposit, Expense, Invoice, Lease, MaintenanceRequest, Payment,
    PaymentAllocation, Property, Tenant, Unit, record_audit,
)

operations_bp = Blueprint("operations", __name__)


def _scope():
    return get_current_landlord_id()


def _money(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None, "amount must be a valid amount."
    if not amount.is_finite() or amount <= 0:
        return None, "amount must be positive."
    return amount, None


def _owned_property(property_id, landlord_id):
    return Property.query.filter_by(id=property_id, owner_id=landlord_id).first()


def _owned_lease(lease_id, landlord_id):
    return (
        Lease.query.join(Unit, Lease.unit_id == Unit.id)
        .join(Property, Unit.property_id == Property.id)
        .filter(Lease.id == lease_id, Property.owner_id == landlord_id).first()
    )


# --- Deposits ---
@operations_bp.post("/api/operations/deposits")
@jwt_required()
def create_deposit():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    data = request.get_json(silent=True) or {}
    lease = _owned_lease(data.get("lease_id") or -1, landlord_id)
    if lease is None:
        return jsonify({"error": "Lease not found."}), 404
    amount, err = _money(data.get("amount"))
    if err:
        return jsonify({"error": err}), 400
    dep = Deposit(lease_id=lease.id, amount=amount, notes=data.get("notes"))
    db.session.add(dep)
    db.session.commit()
    return jsonify({"deposit": _deposit_dict(dep)}), 201


def _deposit_dict(d):
    return {"id": d.id, "lease_id": d.lease_id, "amount": str(d.amount), "status": d.status,
            "received_at": d.received_at.isoformat(),
            "resolved_at": d.resolved_at.isoformat() if d.resolved_at else None, "notes": d.notes}


@operations_bp.get("/api/operations/deposits")
@jwt_required()
def list_deposits():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    query = (
        Deposit.query.join(Lease, Deposit.lease_id == Lease.id)
        .join(Unit, Lease.unit_id == Unit.id).join(Property, Unit.property_id == Property.id)
        .filter(Property.owner_id == landlord_id)
        .order_by(Deposit.created_at.desc())
    )
    rows, total, page, per_page = paginate(query, request.args)
    return jsonify({"deposits": [_deposit_dict(d) for d in rows], **page_fields(total, page, per_page)}), 200


@operations_bp.patch("/api/operations/deposits/<int:deposit_id>")
@jwt_required()
def resolve_deposit(deposit_id):
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("applied", "refunded"):
        return jsonify({"error": "status must be 'applied' or 'refunded'."}), 400
    dep = (
        Deposit.query.join(Lease, Deposit.lease_id == Lease.id)
        .join(Unit, Lease.unit_id == Unit.id).join(Property, Unit.property_id == Property.id)
        .filter(Deposit.id == deposit_id, Property.owner_id == landlord_id).first()
    )
    if dep is None:
        return jsonify({"error": "Deposit not found."}), 404
    if dep.status != "held":
        return jsonify({"error": "Deposit already resolved."}), 409
    dep.status = status
    dep.resolved_at = datetime.now(timezone.utc)
    record_audit(landlord_id, landlord_id, f"deposit_{status}", "deposit", dep.id, {"amount": str(dep.amount)})
    db.session.commit()
    return jsonify({"deposit": _deposit_dict(dep)}), 200


# --- Expenses ---
def _expense_dict(e):
    return {"id": e.id, "property_id": e.property_id, "category": e.category,
            "description": e.description, "amount": str(e.amount),
            "incurred_on": e.incurred_on.isoformat(),
            "paid_on": e.paid_on.isoformat() if e.paid_on else None}


_BUSINESS_TIMEZONE = ZoneInfo("Africa/Nairobi")


def _parse_business_date(value, field):
    """Parse YYYY-MM-DD; reject future dates (Africa/Nairobi today)."""
    try:
        parsed = _date_cls.fromisoformat(value or "")
    except (ValueError, TypeError):
        return None, f"{field} must be YYYY-MM-DD."
    if parsed > datetime.now(_BUSINESS_TIMEZONE).date():
        return None, f"{field} cannot be in the future."
    return parsed, None


@operations_bp.post("/api/operations/expenses")
@jwt_required()
def create_expense():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    data = request.get_json(silent=True) or {}
    prop = _owned_property(data.get("property_id") or -1, landlord_id)
    if prop is None:
        return jsonify({"error": "Property not found."}), 404
    amount, err = _money(data.get("amount"))
    if err:
        return jsonify({"error": err}), 400
    EXPENSE_CATEGORIES = {
        "repairs", "maintenance", "utilities", "insurance", "rates_and_taxes",
        "cleaning", "security", "management", "legal", "other",
    }
    if not isinstance(data.get("category"), str) or data["category"].strip().lower() not in EXPENSE_CATEGORIES:
        return jsonify({"error": "category must be one of: " + ", ".join(sorted(EXPENSE_CATEGORIES)) + "."}), 400
    incurred, err = _parse_business_date(data.get("incurred_on"), "incurred_on")
    if err:
        return jsonify({"error": err}), 400
    paid_on = None
    if data.get("paid_on") is not None:
        paid_on, err = _parse_business_date(data.get("paid_on"), "paid_on")
        if err:
            return jsonify({"error": err}), 400
    exp = Expense(property_id=prop.id, category=data["category"].strip().lower(),
                  description=data.get("description"), amount=amount,
                  incurred_on=incurred, paid_on=paid_on)
    db.session.add(exp)
    db.session.commit()
    return jsonify({"expense": _expense_dict(exp)}), 201


@operations_bp.get("/api/operations/expenses")
@jwt_required()
def list_expenses():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    query = (
        Expense.query.join(Property, Expense.property_id == Property.id)
        .filter(Property.owner_id == landlord_id)
        .order_by(Expense.incurred_on.desc(), Expense.id.desc())
    )
    rows, total, page, per_page = paginate(query, request.args)
    return jsonify({"expenses": [_expense_dict(e) for e in rows], **page_fields(total, page, per_page)}), 200


# --- Maintenance ---
def _maint_dict(m):
    return {"id": m.id, "property_id": m.property_id, "unit_id": m.unit_id,
            "tenant_id": m.tenant_id, "title": m.title, "description": m.description,
            "priority": m.priority, "status": m.status,
            "created_at": m.created_at.isoformat(),
            "resolved_at": m.resolved_at.isoformat() if m.resolved_at else None}


@operations_bp.post("/api/operations/maintenance")
@jwt_required()
def create_maintenance():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    data = request.get_json(silent=True) or {}
    prop = _owned_property(data.get("property_id") or -1, landlord_id)
    if prop is None:
        return jsonify({"error": "Property not found."}), 404
    if not isinstance(data.get("title"), str) or not data["title"].strip():
        return jsonify({"error": "title is required."}), 400
    priority = data.get("priority", "normal")
    if priority not in ("low", "normal", "high", "urgent"):
        return jsonify({"error": "Invalid priority."}), 400
    unit_id = data.get("unit_id")
    if unit_id is not None:
        unit = Unit.query.filter_by(id=unit_id, property_id=prop.id).first()
        if unit is None:
            return jsonify({"error": "Unit does not belong to this property."}), 400
    tenant_id = data.get("tenant_id")
    if tenant_id is not None:
        tenant = Tenant.query.filter_by(id=tenant_id, owner_id=landlord_id).first()
        if tenant is None:
            return jsonify({"error": "Tenant not found."}), 404
    req = MaintenanceRequest(
        property_id=prop.id, unit_id=unit_id, tenant_id=tenant_id,
        title=data["title"].strip(), description=data.get("description"), priority=priority,
    )
    db.session.add(req)
    db.session.commit()
    return jsonify({"request": _maint_dict(req)}), 201


@operations_bp.get("/api/operations/maintenance")
@jwt_required()
def list_maintenance():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    query = (
        MaintenanceRequest.query.join(Property, MaintenanceRequest.property_id == Property.id)
        .filter(Property.owner_id == landlord_id)
        .order_by(MaintenanceRequest.created_at.desc())
    )
    rows, total, page, per_page = paginate(query, request.args)
    return jsonify({"requests": [_maint_dict(m) for m in rows], **page_fields(total, page, per_page)}), 200


@operations_bp.patch("/api/operations/maintenance/<int:request_id>")
@jwt_required()
def update_maintenance(request_id):
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    data = request.get_json(silent=True) or {}
    status = data.get("status")
    if status not in ("open", "in_progress", "done", "cancelled"):
        return jsonify({"error": "Invalid status."}), 400
    req = (
        MaintenanceRequest.query.join(Property, MaintenanceRequest.property_id == Property.id)
        .filter(MaintenanceRequest.id == request_id, Property.owner_id == landlord_id).first()
    )
    if req is None:
        return jsonify({"error": "Maintenance request not found."}), 404
    req.status = status
    if status in ("done", "cancelled"):
        req.resolved_at = datetime.now(timezone.utc)
    db.session.commit()
    return jsonify({"request": _maint_dict(req)}), 200


# --- Vacancies ---
@operations_bp.get("/api/operations/vacancies")
@jwt_required()
def list_vacancies():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    units = (
        Unit.query.join(Property, Unit.property_id == Property.id)
        .filter(Property.owner_id == landlord_id, Unit.is_active.is_(True)).all()
    )
    out = []
    for u in units:
        active = Lease.query.filter_by(unit_id=u.id, is_active=True).first()
        if active is None:
            out.append({"unit_id": u.id, "property_id": u.property_id,
                        "property_name": u.property.name, "unit_number": u.unit_number,
                        "monthly_rent": str(u.monthly_rent)})
    return jsonify({"vacancies": out, "count": len(out)}), 200


# --- Email receipt ---
@operations_bp.post("/api/payments/<int:payment_id>/receipt/email")
@jwt_required()
def email_receipt(payment_id):
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    payment = (
        Payment.query.join(Tenant, Payment.tenant_id == Tenant.id)
        .filter(Payment.id == payment_id, Tenant.owner_id == landlord_id).first()
    )
    if payment is None or payment.receipt is None:
        return jsonify({"error": "Payment/receipt not found."}), 404
    tenant = payment.tenant
    if not tenant.email:
        return jsonify({"error": "Tenant has no email address."}), 400
    sent = send_email(
        tenant.email, f"NyumbaFlow receipt {payment.receipt.receipt_number}",
        f"Hi {tenant.full_name},\n\nPayment received: KES {payment.amount} "
        f"({payment.method}, ref {payment.reference or '—'}).\n"
        f"Receipt: {payment.receipt.receipt_number}\n",
    )
    return jsonify({"sent": bool(sent), "receipt_number": payment.receipt.receipt_number}), 200


# --- CSV exports ---
def _csv_response(filename, headers, rows):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(headers)
    w.writerows(rows)
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename={filename}"})


@operations_bp.get("/api/operations/exports/invoices.csv")
@jwt_required()
def export_invoices():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    rows = (
        Invoice.query.join(Lease, Invoice.lease_id == Lease.id)
        .join(Unit, Lease.unit_id == Unit.id).join(Property, Unit.property_id == Property.id)
        .join(Tenant, Lease.tenant_id == Tenant.id)
        .filter(Property.owner_id == landlord_id)
        .order_by(Invoice.period_start).all()
    )
    data = []
    for inv in rows:
        billed = sum((Decimal(c.amount) for c in inv.charges), Decimal("0.00"))
        paid = sum((Decimal(a.amount) for c in inv.charges for a in c.allocations), Decimal("0.00"))
        data.append([inv.id, inv.lease.tenant.full_name, inv.purpose, inv.status,
                     inv.period_start.isoformat(), inv.due_date.isoformat(),
                     str(billed), str(paid), str(billed - paid)])
    return _csv_response("invoices.csv",
                         ["invoice_id", "tenant", "purpose", "status", "period_start", "due_date", "billed", "paid", "balance"], data)


@operations_bp.get("/api/operations/exports/payments.csv")
@jwt_required()
def export_payments():
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    rows = (
        Payment.query.join(Tenant, Payment.tenant_id == Tenant.id)
        .filter(Tenant.owner_id == landlord_id).order_by(Payment.received_at).all()
    )
    data = [[p.id, p.tenant.full_name, str(p.amount), p.currency, p.method, p.reference or "",
             p.received_at.isoformat(),
             p.receipt.receipt_number if p.receipt else ""] for p in rows]
    return _csv_response("payments.csv",
                         ["payment_id", "tenant", "amount", "currency", "method", "reference", "received_at", "receipt_number"], data)


@operations_bp.patch("/api/operations/expenses/<int:expense_id>")
@jwt_required()
def update_expense(expense_id):
    """Edit an expense, incl. recording/clearing paid_on (M4.1)."""
    landlord_id = _scope()
    if landlord_id is None:
        return jsonify({"error": "An authenticated landlord account is required."}), 403
    exp = (
        Expense.query.join(Property, Expense.property_id == Property.id)
        .filter(Expense.id == expense_id, Property.owner_id == landlord_id).first()
    )
    if exp is None:
        return jsonify({"error": "Expense not found."}), 404
    data = request.get_json(silent=True) or {}
    allowed = {"category", "description", "amount", "incurred_on", "paid_on"}
    if not data or set(data) - allowed:
        return jsonify({"error": "Provide category, description, amount, incurred_on and/or paid_on only."}), 400
    categories = {"repairs", "maintenance", "utilities", "insurance", "rates_and_taxes",
                  "cleaning", "security", "management", "legal", "other"}
    if "category" in data:
        if not isinstance(data["category"], str) or data["category"].strip().lower() not in categories:
            return jsonify({"error": "category must be one of: " + ", ".join(sorted(categories)) + "."}), 400
        exp.category = data["category"].strip().lower()
    if "description" in data:
        exp.description = data["description"]
    if "amount" in data:
        amount, err = _money(data["amount"])
        if err:
            return jsonify({"error": err}), 400
        exp.amount = amount
    if "incurred_on" in data:
        incurred, err = _parse_business_date(data["incurred_on"], "incurred_on")
        if err:
            return jsonify({"error": err}), 400
        exp.incurred_on = incurred
    if "paid_on" in data:
        if data["paid_on"] is None:
            exp.paid_on = None
        else:
            paid_on, err = _parse_business_date(data["paid_on"], "paid_on")
            if err:
                return jsonify({"error": err}), 400
            exp.paid_on = paid_on
    db.session.commit()
    return jsonify({"expense": _expense_dict(exp)}), 200
