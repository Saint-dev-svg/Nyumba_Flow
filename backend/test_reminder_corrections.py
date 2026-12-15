"""Reminder scheduling corrections: rent-due job + weekly overdue cadence."""
import threading
import time
import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

import messaging as messaging_module
import scheduler_jobs
from extensions import db
from messaging import (
    send_arrears_reminders_for_landlord, send_rent_due_reminders_for_landlord,
    weekly_overdue_reminder_key,
)
from models import (
    Charge, Invoice, Lease, MessageLog, Payment, PaymentAllocation, Property,
    Tenant, Unit, User, UtilityBreakdown,
)
from scheduler_jobs import run_registered_job
from test_config import create_test_app
from test_scheduler_b1 import CountingDeliver


@pytest.fixture
def app():
    return create_test_app()


def make_setup(due, *, amount="10000.00", status="issued", paid_amount=None, opt_out=False):
    landlord = User(full_name="Remind Landlord", email=f"rem.{uuid.uuid4().hex}@example.com", role="landlord")
    landlord.set_password("SecurePassword123!")
    db.session.add(landlord)
    db.session.flush()
    prop = Property(owner_id=landlord.id, name=f"P{uuid.uuid4().hex}", address="Nairobi")
    db.session.add(prop)
    db.session.flush()
    unit = Unit(property_id=prop.id, unit_number=f"A{uuid.uuid4().hex[:4]}", bedrooms=1,
                monthly_rent=amount, is_active=True)
    tenant = Tenant(owner_id=landlord.id, full_name="Remind Tenant",
                    email=f"t.{uuid.uuid4().hex}@example.com",
                    phone_number=f"2547{uuid.uuid4().int % 100000000:08d}",
                    whatsapp_enabled=False, messaging_opt_out=opt_out)
    db.session.add_all([unit, tenant])
    db.session.flush()
    lease = Lease(unit_id=unit.id, tenant_id=tenant.id, start_date=date(2026, 1, 1),
                  monthly_rent=amount, is_active=True)
    db.session.add(lease)
    db.session.flush()
    inv = Invoice(lease_id=lease.id, period_start=due - timedelta(days=27), period_end=due,
                  due_date=due, purpose="rent", status=status)
    db.session.add(inv)
    db.session.flush()
    charge = Charge(invoice_id=inv.id, category="rent", description="Rent", amount=amount)
    db.session.add(charge)
    db.session.flush()
    if paid_amount:
        payment = Payment(tenant_id=tenant.id, amount=paid_amount, currency="KES", method="cash")
        db.session.add(payment)
        db.session.flush()
        db.session.add(PaymentAllocation(payment_id=payment.id, charge_id=charge.id, amount=Decimal(paid_amount)))
    db.session.commit()
    return landlord, tenant, lease, inv, charge


def weekly_key(tenant, business_date):
    return weekly_overdue_reminder_key(tenant.id, business_date)


# --- Rent-due reminders ---------------------------------------------------------

def test_rent_due_on_due_date_and_catchup(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    bd = date(2026, 3, 15)
    with app.app_context():
        landlord, tenant, _l, inv, _c = make_setup(due=bd)
        missed_landlord, missed_tenant, _l2, missed_inv, _c2 = make_setup(due=bd - timedelta(days=5))
        # Day before due: nothing.
        assert send_rent_due_reminders_for_landlord(landlord.id, bd - timedelta(days=1)) == []
        db.session.commit()
        logs = send_rent_due_reminders_for_landlord(landlord.id, bd)
        db.session.commit()
        assert len(logs) == 1 and logs[0].template == "rent_due" and logs[0].status == "sent"
        # Catch-up: invoice due 5 days ago (downtime) still gets its one reminder.
        catchup = send_rent_due_reminders_for_landlord(missed_landlord.id, bd)
        db.session.commit()
        assert len(catchup) == 1
        # Duplicate run same occurrence: no second send (stable per-invoice key).
        again = send_rent_due_reminders_for_landlord(landlord.id, bd)
        db.session.commit()
        assert again[0].id == logs[0].id
        assert MessageLog.query.filter_by(tenant_id=tenant.id, template="rent_due").count() == 1
        assert MessageLog.query.filter_by(tenant_id=missed_tenant.id, template="rent_due").count() == 1


def test_rent_due_excludes_paid_and_void(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    bd = date(2026, 3, 15)
    with app.app_context():
        paid_landlord, _t, _l, _i, _c = make_setup(due=bd, paid_amount="10000.00")
        void_landlord, _t2, _l2, _i2, _c2 = make_setup(due=bd, status="void")
        assert send_rent_due_reminders_for_landlord(paid_landlord.id, bd) == []
        assert send_rent_due_reminders_for_landlord(void_landlord.id, bd) == []
        db.session.commit()
        assert deliver.calls == []


def test_rent_due_opt_out_skipped(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    bd = date(2026, 3, 15)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=bd, opt_out=True)
        logs = send_rent_due_reminders_for_landlord(landlord.id, bd)
        db.session.commit()
        assert logs[0].status == "skipped"
        assert deliver.calls == []


# --- Weekly overdue cadence -------------------------------------------------------

def test_overdue_weekly_cadence_and_oldest_invoice_change(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    due1 = date(2026, 3, 10)
    with app.app_context():
        landlord, tenant, lease, inv1, charge1 = make_setup(due=due1)
        # Second, newer overdue invoice (becomes "oldest" once inv1 is paid).
        inv2 = Invoice(lease_id=lease.id, period_start=date(2026, 3, 1), period_end=date(2026, 3, 31),
                       due_date=date(2026, 3, 12), purpose="utilities", status="issued")
        db.session.add(inv2)
        db.session.flush()
        charge2 = Charge(invoice_id=inv2.id, category="utilities", description="Utils", amount="2000.00")
        charge2.utility_breakdowns.extend([
            UtilityBreakdown(category="water", amount=Decimal("1200.00")),
            UtilityBreakdown(category="garbage", amount=Decimal("800.00")),
        ])
        db.session.add(charge2)
        db.session.commit()

        def run(day):
            logs = send_arrears_reminders_for_landlord(
                landlord.id, day, idempotency_key_for=lambda t: weekly_key(t, day))
            db.session.commit()
            return logs

        # First eligible day: due+1 (strictly overdue).
        day1 = due1 + timedelta(days=1)
        assert len(run(day1)) == 1
        # Days 2..6 of the cycle: silence (history-anchored, not date-keyed).
        for offset in range(2, 7):
            assert run(due1 + timedelta(days=offset)) == [], offset
        # Pay off the oldest invoice entirely on day 3-equivalent: cadence
        # must NOT reset even though the oldest overdue invoice changed.
        pay = Payment(tenant_id=tenant.id, amount="10000.00", currency="KES", method="cash")
        db.session.add(pay)
        db.session.flush()
        db.session.add(PaymentAllocation(payment_id=pay.id, charge_id=charge1.id, amount=Decimal("10000.00")))
        db.session.commit()
        assert run(due1 + timedelta(days=3)) == []
        # Day 8: new cycle sends again (now for inv2's balance).
        logs = run(day1 + timedelta(days=7))
        assert len(logs) == 1 and logs[0].status == "sent"
        assert MessageLog.query.filter_by(tenant_id=tenant.id, template="overdue").count() == 2
        assert len(deliver.calls) == 2


def test_overdue_failed_retry_within_same_cycle(app, monkeypatch):
    state = {"n": 0}

    def flaky(channel, recipient, text):
        state["n"] += 1
        return ("failed", None, "down") if state["n"] == 1 else ("sent", "pid-ok", None)

    monkeypatch.setattr(messaging_module, "_deliver", flaky)
    due = date(2026, 3, 10)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=due)
        day1 = due + timedelta(days=1)
        logs1 = send_arrears_reminders_for_landlord(
            landlord.id, day1, idempotency_key_for=lambda t: weekly_key(t, day1))
        db.session.commit()
        assert logs1[0].status == "failed"
        day2 = day1 + timedelta(days=1)
        logs2 = send_arrears_reminders_for_landlord(
            landlord.id, day2, idempotency_key_for=lambda t: weekly_key(t, day2))
        db.session.commit()
        assert logs2[0].id == logs1[0].id and logs2[0].status == "sent"
        assert MessageLog.query.filter_by(tenant_id=tenant.id, template="overdue").count() == 1


def test_downtime_no_reminder_storm(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=date(2026, 3, 1))
        # Scheduler "down" for 7 days (within the catch-up window): one
        # recovery run sends at most the due reminder + one weekly
        # overdue reminder — not one per missed day.
        recovery = date(2026, 3, 8)
        rent_logs = send_rent_due_reminders_for_landlord(landlord.id, recovery)
        db.session.commit()
        overdue_logs = send_arrears_reminders_for_landlord(
            landlord.id, recovery, idempotency_key_for=lambda t: weekly_key(t, recovery))
        db.session.commit()
        assert len(rent_logs) == 1 and len(overdue_logs) == 1
        assert MessageLog.query.filter_by(tenant_id=tenant.id).count() == 2
        # Older than the 7-day catch-up window: no rent-due burst on first
        # deployment; the weekly overdue reminder is the communication.
        old_landlord, old_tenant, *_ = make_setup(due=date(2026, 2, 1))
        assert send_rent_due_reminders_for_landlord(old_landlord.id, recovery) == []
        db.session.commit()


def test_concurrent_rent_due_job_single_execution(app, monkeypatch):
    deliver = CountingDeliver(delay=0.3)
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=date(2026, 3, 15))
        # Isolate the adapter iteration to this landlord.
        monkeypatch.setattr(scheduler_jobs, "_landlord_ids", lambda: [landlord.id])
        alias = f"rent-due-{uuid.uuid4().hex[:8]}"
        scheduler_jobs.JOB_REGISTRY[alias] = scheduler_jobs.JOB_REGISTRY["rent-due-reminders"]
        occurrence = date(2026, 3, 15) + timedelta(days=uuid.uuid4().int % 300)
        # Move invoice due date to the unique occurrence for a clean claim.
        from models import Invoice as _Inv
        inv = _Inv.query.filter_by(lease_id=Lease.query.filter_by(tenant_id=tenant.id).one().id).one()
        inv.due_date = occurrence
        db.session.commit()
        outcomes = {}

        def worker(name):
            with app.app_context():
                outcomes[name] = run_registered_job(alias, occurrence).outcome

        t1 = threading.Thread(target=worker, args=("a",))
        t1.start()
        time.sleep(0.15)  # let A claim + enter delivery
        t2 = threading.Thread(target=worker, args=("b",))
        t2.start()
        t1.join(timeout=20)
        t2.join(timeout=20)
        assert sorted(outcomes.values()) == ["skipped_locked", "succeeded"]
        assert len(deliver.calls) == 1


def _today_nairobi():
    from messaging import BUSINESS_TIMEZONE
    from datetime import datetime
    return datetime.now(BUSINESS_TIMEZONE).date()


def _endpoint_headers(landlord):
    from flask_jwt_extended import create_access_token
    token = create_access_token(identity=str(landlord.id), additional_claims={"tv": 0})
    return {"Authorization": f"Bearer {token}"}


def test_manual_single_then_scheduled_shares_cycle(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=_today_nairobi() - timedelta(days=3))
        today = _today_nairobi()
        with app.test_client() as client:
            manual = client.post(
                f"/api/messaging/reminders/{tenant.id}", headers=_endpoint_headers(landlord),
                json={"template": "overdue", "amount": "10000.00"})
            assert manual.status_code == 201 and manual.get_json()["message"]["status"] == "sent"
            # Scheduled service same day: cadence gate skips.
            scheduled = send_arrears_reminders_for_landlord(
                landlord.id, today, idempotency_key_for=lambda t: weekly_overdue_reminder_key(t.id, today))
            db.session.commit()
            assert scheduled == []
        assert len(deliver.calls) == 1


def test_scheduled_then_manual_single_deduplicated(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=_today_nairobi() - timedelta(days=3))
        today = _today_nairobi()
        logs = send_arrears_reminders_for_landlord(
            landlord.id, today, idempotency_key_for=lambda t: weekly_overdue_reminder_key(t.id, today))
        db.session.commit()
        assert len(logs) == 1
        with app.test_client() as client:
            manual = client.post(
                f"/api/messaging/reminders/{tenant.id}", headers=_endpoint_headers(landlord),
                json={"template": "overdue", "amount": "10000.00"})
            assert manual.status_code == 200
            body = manual.get_json()
            assert body["deduplicated"] is True
            assert body["message"]["id"] == logs[0].id
        assert len(deliver.calls) == 1


def test_repeated_manual_requests_within_cycle_and_after(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=_today_nairobi() - timedelta(days=3))
        headers = _endpoint_headers(landlord)
        url = f"/api/messaging/reminders/{tenant.id}"
        with app.test_client() as client:
            first = client.post(url, headers=headers, json={"template": "overdue", "amount": "1"})
            second = client.post(url, headers=headers, json={"template": "overdue", "amount": "1"})
            assert first.status_code == 201
            assert second.status_code == 200 and second.get_json()["deduplicated"] is True
        assert len(deliver.calls) == 1
        # After the 7-day interval (seed an 8-day-old cycle anchor): sends again.
        today = _today_nairobi()
        old_anchor = today - timedelta(days=8)
        db.session.add(MessageLog(
            landlord_id=landlord.id, tenant_id=tenant.id, channel="sms", template="overdue",
            recipient=tenant.phone_number, status="sent",
            idempotency_key=f"overdue:{tenant.id}:{old_anchor.isoformat()}",
        ))
        db.session.commit()
        with app.test_client() as client:
            third = client.post(url, headers=headers, json={"template": "overdue", "amount": "1"})
            assert third.status_code == 201
        assert len(deliver.calls) == 2


def test_single_manual_unauthorized_and_optout(app, monkeypatch):
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    with app.app_context():
        landlord, tenant, *_ = make_setup(due=_today_nairobi() - timedelta(days=3))
        other_landlord, _t2, *_ = make_setup(due=_today_nairobi() - timedelta(days=3))
        with app.test_client() as client:
            foreign = client.post(
                f"/api/messaging/reminders/{tenant.id}", headers=_endpoint_headers(other_landlord),
                json={"template": "overdue", "amount": "1"})
            assert foreign.status_code == 404
        opt_landlord, opt_tenant, *_ = make_setup(due=_today_nairobi() - timedelta(days=3), opt_out=True)
        with app.test_client() as client:
            skipped = client.post(
                f"/api/messaging/reminders/{opt_tenant.id}", headers=_endpoint_headers(opt_landlord),
                json={"template": "overdue", "amount": "1"})
            assert skipped.status_code == 201
            assert skipped.get_json()["message"]["status"] == "skipped"
        assert deliver.calls == []


def test_manual_arrears_endpoint_property_filter(app, monkeypatch):
    from flask_jwt_extended import create_access_token
    deliver = CountingDeliver()
    monkeypatch.setattr(messaging_module, "_deliver", deliver)
    with app.app_context():
        landlord, tenant, lease, inv, _c = make_setup(due=_today_nairobi() - timedelta(days=3))
        _p2, tenant2, *_ = (None, None)
        # Second tenant/property via a fresh setup on the same landlord is
        # complex; instead verify filter scoping + foreign 404 on this one.
        token = create_access_token(identity=str(landlord.id), additional_claims={"tv": 0})
        headers = {"Authorization": f"Bearer {token}"}
        prop_id = inv.lease.unit.property_id
        from models import Property as _Property
        other_prop = _Property(owner_id=landlord.id, name=f"Other{uuid.uuid4().hex[:6]}", address="Nairobi")
        db.session.add(other_prop)
        db.session.commit()
        with app.test_client() as client:
            # Foreign/other empty property: nothing sent (cadence key unused).
            empty = client.post("/api/messaging/arrears-reminders", headers=headers,
                                json={"property_id": other_prop.id})
            assert empty.status_code == 201 and empty.get_json()["count"] == 0
            # Matching property: sends once.
            hit = client.post("/api/messaging/arrears-reminders", headers=headers,
                              json={"property_id": prop_id})
            assert hit.status_code == 201 and hit.get_json()["count"] == 1
            foreign = client.post("/api/messaging/arrears-reminders", headers=headers,
                                  json={"property_id": 999999999})
            assert foreign.status_code == 404
