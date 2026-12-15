"""M4.1: dual-basis reporting (cash vs accrual), paid_on, received_at."""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from extensions import db
from models import Expense, Payment, PaymentAllocation, Receipt, Tenant
from test_config import create_test_app
from test_reports import _auth_header, _invoice, _landlord, _lease, report_records  # noqa: F401


@pytest.fixture
def app():
    return create_test_app()


def _cleanup_expenses(app, prop_id):
    with app.app_context():
        Expense.query.filter_by(property_id=prop_id).delete()
        db.session.commit()


def test_cash_income_uses_received_at_not_allocation_date(app, report_records):
    with app.app_context():
        landlord = _landlord("m41_cash", report_records)
        prop, tenant, lease = _lease(landlord.id, "m41_cash", report_records)
        inv, charge = _invoice(
            lease, "rent", "issued", datetime(2026, 2, 5, tzinfo=timezone.utc),
            "10000.00", report_records, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28),
        )
        # Cash received in February, allocated in March (delayed allocation):
        # February cash income must count it; March allocations_received must not.
        payment = Payment(tenant_id=tenant.id, amount=Decimal("4000.00"), currency="KES", method="cash",
                          received_at=datetime(2026, 2, 20, tzinfo=timezone.utc))
        db.session.add(payment)
        db.session.flush()
        report_records["payments"].append(payment.id)
        db.session.add(PaymentAllocation(
            payment_id=payment.id, charge_id=charge.id, amount=Decimal("4000.00"),
            created_at=datetime(2026, 3, 5, tzinfo=timezone.utc)))
        # Unallocated cash: another payment never allocated.
        unallocated = Payment(tenant_id=tenant.id, amount=Decimal("1500.00"), currency="KES",
                               method="cash", received_at=datetime(2026, 2, 21, tzinfo=timezone.utc))
        db.session.add(unallocated)
        db.session.flush()
        report_records["payments"].append(unallocated.id)
        db.session.commit()
        headers = _auth_header(landlord.id)
        prop_id = prop.id

    try:
        with app.test_client() as client:
            feb = client.get("/api/reports/financial?month=2026-02", headers=headers).get_json()
            mar = client.get("/api/reports/financial?month=2026-03", headers=headers).get_json()
        assert feb["cash_income_during_month"] == "4000.00"
        assert feb["allocations_received_during_month"]["total"] == "0.00"
        assert mar["cash_income_during_month"] == "0.00"
        assert mar["allocations_received_during_month"]["total"] == "4000.00"
        # Unallocated payment excluded from cash income, reported as stock.
        assert feb["unallocated_cash"] == "1500.00"
        assert feb["cash_noi_during_month"] == "4000.00"
    finally:
        _cleanup_expenses(app, prop_id)


def test_cash_vs_accrual_expenses_paid_on(app, report_records):
    with app.app_context():
        landlord = _landlord("m41_exp", report_records)
        prop, tenant, lease = _lease(landlord.id, "m41_exp", report_records)
        db.session.add_all([
            # Incurred Mar, paid Apr → accrual Mar, cash Apr.
            Expense(property_id=prop.id, category="repairs", amount=Decimal("1000.00"),
                    incurred_on=date(2026, 3, 10), paid_on=date(2026, 4, 5)),
            # Prepaid: paid Feb for March service → cash Feb, accrual Mar.
            Expense(property_id=prop.id, category="insurance", amount=Decimal("600.00"),
                    incurred_on=date(2026, 3, 1), paid_on=date(2026, 2, 15)),
            # Historical NULL paid_on: excluded from cash, shown separately.
            Expense(property_id=prop.id, category="cleaning", amount=Decimal("300.00"),
                    incurred_on=date(2026, 3, 20)),
        ])
        db.session.commit()
        headers = _auth_header(landlord.id)
        prop_id = prop.id
    try:
        with app.test_client() as client:
            mar = client.get("/api/reports/financial?month=2026-03", headers=headers).get_json()
            feb = client.get("/api/reports/financial?month=2026-02", headers=headers).get_json()
        # Accrual expenses (incurred in March): 1000 + 600 + 300.
        assert mar["accrual_expenses_during_month"] == "1900.00"
        assert mar["expenses_during_month"]["total"] == "1900.00"
        # Cash expenses in March: none paid_on in March.
        assert mar["cash_expenses_during_month"] == "0.00"
        assert feb["cash_expenses_during_month"] == "600.00"
        # NULL paid_on stock reported, not labelled unpaid.
        assert mar["expenses_without_recorded_payment_date"]["total"] == "300.00"
        assert "NOT confirmed unpaid" in mar["definitions"]["expenses_without_recorded_payment_date"]
        assert "not a complete net-cash-flow" in mar["definitions"]["cash_income_during_month"]
    finally:
        _cleanup_expenses(app, prop_id)


def test_accrual_income_proration_across_month_boundary(app, report_records):
    with app.app_context():
        landlord = _landlord("m41_acc", report_records)
        prop, tenant, lease = _lease(landlord.id, "m41_acc", report_records)
        # Invoice period Feb 16 – Mar 15 (28 days): 10000 * 14/28 = 5000 in Feb, 15/28 in Mar.
        inv, charge = _invoice(
            lease, "rent", "issued", datetime(2026, 2, 16, tzinfo=timezone.utc),
            "10000.00", report_records, period_start=date(2026, 2, 16), period_end=date(2026, 3, 15),
        )
        # Draft invoice overlapping March must not count as earned.
        _invoice(
            lease, "other", "draft", None, "7777.00", report_records,
            period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
        )
        db.session.commit()
        headers = _auth_header(landlord.id)
    with app.test_client() as client:
        feb = client.get("/api/reports/financial?month=2026-02", headers=headers).get_json()
        mar = client.get("/api/reports/financial?month=2026-03", headers=headers).get_json()
    assert feb["accrual_income_during_month"] == "4642.86"  # 13/28 days in Feb
    assert mar["accrual_income_during_month"] == "5357.14"  # 15/28 days in Mar
    assert mar["accrual_noi_during_month"] == "5357.14"
    # Billed (issued-at) view is unchanged and distinct from earned accrual:
    assert feb["billed_during_month"]["total"] == "10000.00"
    assert mar["billed_during_month"]["total"] == "0.00"


def test_expense_future_dates_rejected_and_prepaid_allowed(app, report_records):
    with app.app_context():
        landlord = _landlord("m41_dates", report_records)
        prop, _t, _l = _lease(landlord.id, "m41_dates", report_records)
        headers = _auth_header(landlord.id)
        prop_id = prop.id
        future = "2999-01-01"
        with app.test_client() as client:
            bad_incurred = client.post("/api/operations/expenses", headers=headers, json={
                "property_id": prop.id, "category": "repairs", "amount": "100.00",
                "incurred_on": future})
            assert bad_incurred.status_code == 400
            bad_paid = client.post("/api/operations/expenses", headers=headers, json={
                "property_id": prop.id, "category": "repairs", "amount": "100.00",
                "incurred_on": "2026-03-01", "paid_on": future})
            assert bad_paid.status_code == 400
            prepaid = client.post("/api/operations/expenses", headers=headers, json={
                "property_id": prop.id, "category": "insurance", "amount": "1200.00",
                "incurred_on": "2026-03-01", "paid_on": "2026-02-01"})
            assert prepaid.status_code == 201
            exp_id = prepaid.get_json()["expense"]["id"]
            assert prepaid.get_json()["expense"]["paid_on"] == "2026-02-01"
            # PATCH records payment date later; clearing with null works too.
            cleared = client.patch(f"/api/operations/expenses/{exp_id}", headers=headers,
                                   json={"paid_on": None})
            assert cleared.status_code == 200 and cleared.get_json()["expense"]["paid_on"] is None
            paid = client.patch(f"/api/operations/expenses/{exp_id}", headers=headers,
                                json={"paid_on": "2026-03-05"})
            assert paid.get_json()["expense"]["paid_on"] == "2026-03-05"
        _cleanup_expenses(app, prop_id)


def test_manual_payment_received_at_validation_and_attribution(app, report_records):
    with app.app_context():
        landlord = _landlord("m41_recv", report_records)
        prop, tenant, lease = _lease(landlord.id, "m41_recv", report_records)
        inv, charge = _invoice(
            lease, "rent", "issued", datetime(2026, 2, 2, tzinfo=timezone.utc),
            "10000.00", report_records, period_start=date(2026, 2, 1), period_end=date(2026, 2, 28),
        )
        headers = _auth_header(landlord.id)
        tenant_id = tenant.id
        with app.test_client() as client:
            future = client.post("/api/payments", headers=headers, json={
                "tenant_id": tenant_id, "amount": "1000.00", "method": "cash", "received_at": "2999-01-01"})
            assert future.status_code == 400
            created = client.post("/api/payments", headers=headers, json={
                "tenant_id": tenant_id, "amount": "1000.00", "method": "cash",
                "received_at": "2026-02-10"})
            assert created.status_code == 201
            payment_id = created.get_json()["payment"]["id"]
            assert created.get_json()["payment"]["received_at"].startswith("2026-02-09")
            report_records["payments"].append(payment_id)
            alloc = client.post(f"/api/payments/{payment_id}/allocations",
                                headers={**headers, "Idempotency-Key": "m41-alloc-1"},
                                json={"allocations": [{"charge_id": charge.id, "amount": "1000.00"}]})
            assert alloc.status_code == 200
            feb = client.get("/api/reports/financial?month=2026-02", headers=headers).get_json()
        assert feb["cash_income_during_month"] == "1000.00"
        db.session.rollback()  # reports run read-only; end that txn first
        from models import PaymentAllocationRequest
        PaymentAllocationRequest.query.filter_by(payment_id=payment_id).delete()
        Receipt.query.filter_by(payment_id=payment_id).delete()
        db.session.commit()


def test_accrual_excludes_void_and_isolates_landlords(app, report_records):
    with app.app_context():
        landlord = _landlord("m41_void", report_records)
        other = _landlord("m41_other", report_records)
        prop, tenant, lease = _lease(landlord.id, "m41_void", report_records)
        _invoice(
            lease, "rent", "void", datetime(2026, 3, 2, tzinfo=timezone.utc),
            "9999.00", report_records, period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
        )
        _invoice(
            lease, "other", "issued", datetime(2026, 3, 2, tzinfo=timezone.utc),
            "1000.00", report_records, period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
        )
        db.session.commit()
        headers = _auth_header(landlord.id)
        other_headers = _auth_header(other.id)
    with app.test_client() as client:
        mar = client.get("/api/reports/financial?month=2026-03", headers=headers).get_json()
        other_mar = client.get("/api/reports/financial?month=2026-03", headers=other_headers).get_json()
    assert mar["accrual_income_during_month"] == "1000.00"  # void 9999 excluded
    assert other_mar["accrual_income_during_month"] == "0.00"
    assert other_mar["cash_income_during_month"] == "0.00"


def test_csv_contains_dual_basis_rows(app, report_records):
    with app.app_context():
        landlord = _landlord("m41_csv", report_records)
        _prop, _t, _l = _lease(landlord.id, "m41_csv", report_records)
        db.session.commit()
        headers = _auth_header(landlord.id)
    with app.test_client() as client:
        body = client.get("/api/reports/financial.csv?month=2026-03", headers=headers).get_data(as_text=True)
    assert "cash_noi_during_month,total," in body
    assert "accrual_noi_during_month,total," in body
    assert "expenses_without_recorded_payment_date,total," in body
    assert "unallocated_cash,total," in body
