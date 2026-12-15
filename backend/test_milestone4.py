"""Milestone 4: expenses/NOI, occupancy, category validation, CSV exports."""
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest

from extensions import db
from models import Expense, Payment, PaymentAllocation, Unit
from test_config import create_test_app
from test_reports import _auth_header, _invoice, _landlord, _lease, report_records  # noqa: F401 fixture re-export

app_fixture = pytest.fixture(create_test_app)


@pytest.fixture
def app():
    return create_test_app()


def test_financial_report_expenses_and_cash_noi(app, report_records):
    with app.app_context():
        landlord = _landlord("m4_noi", report_records)
        prop, tenant, lease = _lease(landlord.id, "m4_noi", report_records)
        inv, charge = _invoice(
            lease, "rent", "issued", datetime(2026, 3, 5, tzinfo=timezone.utc),
            "10000.00", report_records, period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
        )
        payment = Payment(tenant_id=tenant.id, amount=Decimal("6000.00"), currency="KES",
                          method="cash", received_at=datetime(2026, 3, 10, tzinfo=timezone.utc))
        db.session.add(payment)
        db.session.flush()
        report_records["payments"].append(payment.id)
        db.session.add(PaymentAllocation(
            payment_id=payment.id, charge_id=charge.id, amount=Decimal("6000.00"),
            created_at=datetime(2026, 3, 10, tzinfo=timezone.utc)))
        db.session.add(Expense(property_id=prop.id, category="repairs", amount=Decimal("2500.00"),
                               incurred_on=date(2026, 3, 12)))
        expense2 = Expense(property_id=prop.id, category="cleaning", amount=Decimal("500.00"),
                           incurred_on=date(2026, 3, 20))
        db.session.add(expense2)
        # Out-of-month expense must not count.
        db.session.add(Expense(property_id=prop.id, category="repairs", amount=Decimal("999.00"),
                               incurred_on=date(2026, 2, 20)))
        db.session.commit()
        headers = _auth_header(landlord.id)
        prop_id = prop.id

    with app.test_client() as client:
        resp = client.get("/api/reports/financial?month=2026-03", headers=headers)
    assert resp.status_code == 200
    data = resp.get_json()
    # Billed (issued) is NOT income: 10000 billed, 6000 collected, 3000 expenses.
    assert data["billed_during_month"]["total"] == "10000.00"
    assert data["allocations_received_during_month"]["total"] == "6000.00"
    assert data["expenses_during_month"]["total"] == "3000.00"
    assert data["expenses_during_month"]["by_category"] == {"repairs": "2500.00", "cleaning": "500.00"}
    assert data["net_operating_income_during_month"] == "3000.00"
    # M4.1: accurate alias carries the identical (unchanged) value.
    assert data["operating_result_during_month"] == "3000.00"
    assert "Cash-basis" not in data["definitions"]["net_operating_income_during_month"]
    with app.app_context():
        Expense.query.filter_by(property_id=prop_id).delete()
        db.session.commit()
    prop_row = data["property_breakdown"][0]
    assert prop_row["expenses_during_month"] == "3000.00"
    assert prop_row["net_operating_income_during_month"] == "3000.00"
    assert prop_row["operating_result_during_month"] == "3000.00"


def test_occupancy_report(app, report_records):
    with app.app_context():
        landlord = _landlord("m4_occ", report_records)
        prop, tenant, lease = _lease(landlord.id, "m4_occ", report_records)
        second = Unit(property_id=prop.id, unit_number="B9", bedrooms=1,
                      monthly_rent=Decimal("8000.00"), is_active=True)
        db.session.add(second)
        db.session.commit()
        headers = _auth_header(landlord.id)
    with app.test_client() as client:
        resp = client.get("/api/reports/occupancy?month=2026-03", headers=headers)
    assert resp.status_code == 200
    data = resp.get_json()
    assert data["total_units"] == 2
    assert data["occupied_units"] == 1
    assert data["vacant_units"] == 1
    assert data["occupancy_rate_percent"] == "50.00"


def test_expense_category_validation(app, report_records):
    with app.app_context():
        landlord = _landlord("m4_cat", report_records)
        prop, _t, _l = _lease(landlord.id, "m4_cat", report_records)
        headers = _auth_header(landlord.id)
        with app.test_client() as client:
            bad = client.post("/api/operations/expenses", headers=headers, json={
                "property_id": prop.id, "category": "luxury", "amount": "100.00",
                "incurred_on": "2026-03-01"})
            assert bad.status_code == 400
            ok = client.post("/api/operations/expenses", headers=headers, json={
                "property_id": prop.id, "category": "Repairs", "amount": "100.00",
                "incurred_on": "2026-03-01"})
            assert ok.status_code == 201
            assert ok.get_json()["expense"]["category"] == "repairs"
        with app.app_context():
            Expense.query.filter_by(property_id=prop.id).delete()
            db.session.commit()


def test_financial_and_arrears_csv_exports(app, report_records):
    from test_reports import _set_invoice_due_date
    from datetime import timedelta
    with app.app_context():
        landlord = _landlord("m4_csv", report_records)
        prop, tenant, lease = _lease(landlord.id, "m4_csv", report_records)
        inv, charge = _invoice(
            lease, "rent", "issued", datetime(2026, 3, 5, tzinfo=timezone.utc),
            "10000.00", report_records, period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
        )
        from reports import BUSINESS_TIMEZONE
        _set_invoice_due_date(inv, datetime.now(BUSINESS_TIMEZONE).date() - timedelta(days=3))
        db.session.add(Expense(property_id=prop.id, category="repairs", amount=Decimal("250.00"),
                               incurred_on=date(2026, 3, 12)))
        db.session.commit()
        headers = _auth_header(landlord.id)
        prop_id = prop.id
    with app.test_client() as client:
        fin = client.get("/api/reports/financial.csv?month=2026-03", headers=headers)
        assert fin.status_code == 200 and "text/csv" in fin.mimetype
        body = fin.get_data(as_text=True)
        assert "expenses_during_month,total,250.00" in body
        assert "net_operating_income_during_month,total,-250.00" in body
        arr = client.get("/api/reports/arrears.csv", headers=headers)
        assert arr.status_code == 200 and "text/csv" in arr.mimetype
        assert "10000.00" in arr.get_data(as_text=True)
    with app.app_context():
        Expense.query.filter_by(property_id=prop_id).delete()
        db.session.commit()
