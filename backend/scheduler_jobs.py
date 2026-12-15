"""Scheduler Phase B2: scheduled-job execution layer (no loop yet).

A runner executes ONE named job occurrence (job_name, scheduled_for)
safely under concurrency and crashes:

- A PostgreSQL session-level advisory lock (per job name, on a dedicated
  connection) ensures only one instance executes that job at a time.
- The ScheduledJobRun unique (job_name, scheduled_for) row is the
  occurrence claim/history: inserted as ``running`` before execution,
  finished as ``succeeded``/``failed`` afterwards.
- Crash recovery: if we acquire the advisory lock and find a ``running``
  row, no executor holds the lock, so that row is abandoned — it is
  recovered (previous attempt preserved in counts) and re-executed.
  A genuinely active executor holds the lock, so contenders skip
  instead of recovering its live run.

Transaction ownership: job functions commit in small units (per
landlord) themselves via the Phase A services; the runner only owns
the JobRun claim/finish transactions. Message delivery remains
at-least-once (see messaging.send_tenant_message): a provider may
accept a message whose claiming transaction later rolls back.
"""
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from billing import generate_subscription_invoice_for_landlord
from extensions import db
from messaging import (
    flush_queued_messages, send_arrears_reminders_for_landlord,
    send_rent_due_reminders_for_landlord,
    weekly_overdue_reminder_key,
)
from mailer import send_email
from models import MessageLog, ScheduledJobRun, Subscription, SubscriptionInvoice, User
from utility_billing import generate_monthly_drafts_for_landlord


@dataclass
class JobRunResult:
    run_id: int | None
    outcome: str  # succeeded | failed | skipped_locked | skipped_duplicate
    counts: dict | None = None


@contextmanager
def _advisory_lock(engine, job_name):
    """Hold a session-level advisory lock on a dedicated connection."""
    connection = engine.connect()
    acquired = False
    try:
        acquired = bool(connection.execute(
            text("SELECT pg_try_advisory_lock(hashtext(:key))"),
            {"key": f"scheduler:{job_name}"},
        ).scalar())
        yield acquired
    finally:
        try:
            if acquired:
                connection.execute(
                    text("SELECT pg_advisory_unlock(hashtext(:key))"),
                    {"key": f"scheduler:{job_name}"},
                )
        finally:
            connection.close()  # closing also releases any held lock


def _previous_attempt(run):
    return {
        "status": run.status,
        "started_at": run.started_at.isoformat() if run.started_at else None,
        "finished_at": run.finished_at.isoformat() if run.finished_at else None,
        "error": run.error,
        "counts": run.counts,
    }


def _claim_occurrence(job_name, scheduled_for, now):
    """Return (run, already_succeeded). Caller must hold the advisory lock."""
    existing = ScheduledJobRun.query.filter_by(
        job_name=job_name, scheduled_for=scheduled_for).first()
    if existing is not None and existing.status == "succeeded":
        return existing, True
    if existing is None:
        run = ScheduledJobRun(
            job_name=job_name, scheduled_for=scheduled_for,
            status="running", started_at=now,
        )
        db.session.add(run)
        try:
            db.session.commit()
            return run, False
        except IntegrityError:
            db.session.rollback()
            existing = ScheduledJobRun.query.filter_by(
                job_name=job_name, scheduled_for=scheduled_for).first()
            if existing is not None and existing.status == "succeeded":
                return existing, True
            if existing is None:
                raise
    # existing is running (abandoned: we hold the lock) or failed: retry it.
    recovered = existing.status == "running"
    counts = dict(existing.counts or {})
    previous = list(counts.get("previous_attempts") or [])
    previous.append(_previous_attempt(existing))
    counts["previous_attempts"] = previous
    if recovered:
        counts["recovered_abandoned"] = True
    existing.status = "running"
    existing.started_at = now
    existing.finished_at = None
    existing.error = None
    existing.counts = counts
    db.session.commit()
    return existing, False


def run_scheduled_job(job_name, scheduled_for, job_fn):
    """Execute one occurrence of ``job_fn(business_date) -> counts``.

    Returns a JobRunResult. Re-raises the job's exception after marking
    the run ``failed``. Contending or already-succeeded occurrences
    return ``skipped_locked``/``skipped_duplicate`` without executing.
    Must be called inside a Flask app context (uses the app DB session).
    """
    with _advisory_lock(db.engine, job_name) as acquired:
        if not acquired:
            existing = ScheduledJobRun.query.filter_by(
                job_name=job_name, scheduled_for=scheduled_for).first()
            return JobRunResult(
                existing.id if existing else None, "skipped_locked",
                existing.counts if existing else None,
            )
        run, already_succeeded = _claim_occurrence(
            job_name, scheduled_for, datetime.now(timezone.utc))
        if already_succeeded:
            return JobRunResult(run.id, "skipped_duplicate", run.counts)
        base_counts = dict(run.counts or {})
        try:
            result_counts = job_fn(scheduled_for) or {}
        except Exception as exc:
            db.session.rollback()
            run = db.session.get(ScheduledJobRun, run.id)
            run.status = "failed"
            run.finished_at = datetime.now(timezone.utc)
            run.error = str(exc)[:2000]
            db.session.commit()
            raise
        run = db.session.get(ScheduledJobRun, run.id)
        run.status = "succeeded"
        run.finished_at = datetime.now(timezone.utc)
        merged = {**base_counts, **result_counts}
        run.counts = merged
        run.error = None
        db.session.commit()
        return JobRunResult(run.id, "succeeded", merged)


# --- Registered jobs (Phase A services, per-landlord commits) ----------------

JOB_REGISTRY = {}


def register_job(name):
    def decorator(fn):
        JOB_REGISTRY[name] = fn
        return fn
    return decorator


def _landlord_ids():
    return [u.id for u in User.query.filter_by(role="landlord", is_active=True).order_by(User.id).all()]


@register_job("monthly-drafts")
def _monthly_drafts_job(business_date):
    counts = {"landlords": 0, "created": 0, "already_existing": 0, "needs_readings": 0, "failed_landlords": 0}
    failed_ids = []
    for landlord_id in _landlord_ids():
        counts["landlords"] += 1
        result, error = generate_monthly_drafts_for_landlord(
            landlord_id, business_date=business_date)
        if error or result is None:
            counts["failed_landlords"] += 1
            failed_ids.append(landlord_id)
            continue
        counts["created"] += result["created_count"]
        counts["already_existing"] += result["already_existing_count"]
        counts["needs_readings"] += result["needs_reading_count"]
    if failed_ids:
        # Occurrence must FAIL (retryable next tick), not succeed-and-skip:
        # per-landlord work is idempotent, so a retry only fills the gaps.
        raise RuntimeError(f"monthly-drafts failed for landlords: {failed_ids}")
    return counts


@register_job("rent-due-reminders")
def _rent_due_reminders_job(business_date):
    counts = {"landlords": 0, "messages": 0, "sent": 0, "queued": 0, "failed": 0, "skipped": 0, "failed_landlords": 0}
    failed_ids = []
    for landlord_id in _landlord_ids():
        counts["landlords"] += 1
        try:
            logs = send_rent_due_reminders_for_landlord(landlord_id, business_date)
            db.session.commit()  # small unit: one landlord per transaction
        except Exception:
            db.session.rollback()
            counts["failed_landlords"] += 1
            failed_ids.append(landlord_id)
            continue
        for log in logs:
            counts["messages"] += 1
            if log.status in counts:
                counts[log.status] += 1
    if failed_ids:
        raise RuntimeError(f"rent-due-reminders failed for landlords: {failed_ids}")
    return counts


@register_job("arrears-reminders")
def _arrears_reminders_job(business_date):
    counts = {"landlords": 0, "messages": 0, "sent": 0, "queued": 0, "failed": 0, "skipped": 0, "failed_landlords": 0}
    failed_ids = []
    for landlord_id in _landlord_ids():
        counts["landlords"] += 1
        try:
            logs = send_arrears_reminders_for_landlord(
                landlord_id, business_date,
                idempotency_key_for=lambda tenant: f"overdue:{tenant.id}:{business_date.isoformat()}",
            )
            db.session.commit()  # small unit: one landlord per transaction
        except Exception:
            db.session.rollback()
            counts["failed_landlords"] += 1
            failed_ids.append(landlord_id)
            continue
        for log in logs:
            counts["messages"] += 1
            if log.status in counts:
                counts[log.status] += 1
    if failed_ids:
        raise RuntimeError(f"arrears-reminders failed for landlords: {failed_ids}")
    return counts


@register_job("subscription-invoices")
def _subscription_invoices_job(business_date):
    counts = {"subscriptions": 0, "created": 0, "existing": 0, "failed_subscriptions": 0}
    failed_ids = []
    subscription_rows = (
        Subscription.query.filter(Subscription.status != "cancelled").order_by(Subscription.id).all()
    )
    for sub in subscription_rows:
        counts["subscriptions"] += 1
        try:
            _inv, created, error = generate_subscription_invoice_for_landlord(
                sub.landlord_id, business_date)
        except Exception:
            db.session.rollback()
            counts["failed_subscriptions"] += 1
            failed_ids.append(sub.id)
            continue
        if error:
            counts["failed_subscriptions"] += 1
            failed_ids.append(sub.id)
            continue
        counts["created" if created else "existing"] += 1
    if failed_ids:
        raise RuntimeError(f"subscription-invoices failed for subscriptions: {failed_ids}")
    return counts


def run_registered_job(job_name, scheduled_for):
    """Execute a registered job occurrence by name."""
    if job_name not in JOB_REGISTRY:
        raise KeyError(f"Unknown scheduled job: {job_name}")
    return run_scheduled_job(job_name, scheduled_for, JOB_REGISTRY[job_name])


@register_job("message-outbox")
def _message_outbox_job(business_date):
    """Flush queued messages (provider configured after they queued)."""
    return flush_queued_messages(limit=100)


@register_job("subscription-lifecycle")
def _subscription_lifecycle_job(business_date):
    """Period-end cancellation + past_due transitions (M7 Stage C).

    Idempotent: only actual transitions are written/audited. Gate
    enforcement stays date-based in authorization.py; this keeps the
    stored status truthful for reporting.
    """
    from datetime import datetime, timezone
    counts = {"cancelled": 0, "past_due": 0}
    for sub in Subscription.query.order_by(Subscription.id).all():
        changed = False
        if (
            sub.cancel_at_period_end and sub.status != "cancelled"
            and sub.current_period_end is not None
            and sub.current_period_end.date() <= business_date
        ):
            sub.status = "cancelled"
            sub.cancelled_at = sub.current_period_end
            sub.cancel_at_period_end = False
            counts["cancelled"] += 1
            changed = True
        elif (
            sub.status == "active" and sub.current_period_end is not None
            and sub.current_period_end.date() < business_date
            and SubscriptionInvoice.query.filter_by(
                subscription_id=sub.id, status="open").first() is not None
        ):
            sub.status = "past_due"
            counts["past_due"] += 1
            changed = True
        if changed:
            from models import record_audit
            record_audit(sub.landlord_id, sub.landlord_id, "subscription_lifecycle_transition",
                         "subscription", sub.id, {"status": sub.status})
            db.session.commit()
    return counts


@register_job("subscription-dunning")
def _subscription_dunning_job(business_date):
    """Email landlords about due-soon/overdue subscription invoices (M7).

    Weekly-cycle idempotency keys (subdun:{sub}:{invoice}:{anchor});
    failed deliveries retry the same row on the next run; sent/queued
    rows are terminal for their cycle. One commit per invoice.
    """
    from datetime import timedelta
    counts = {"messages": 0, "sent": 0, "queued": 0, "failed": 0, "skipped": 0}
    subs = Subscription.query.filter(Subscription.status != "cancelled").order_by(Subscription.id).all()
    for sub in subs:
        landlord = db.session.get(User, sub.landlord_id)
        if landlord is None or not landlord.email:
            counts["skipped"] += 1
            continue
        open_invoices = (
            SubscriptionInvoice.query.filter_by(subscription_id=sub.id, status="open")
            .order_by(SubscriptionInvoice.due_date).all()
        )
        for inv in open_invoices:
            delta = (inv.due_date - business_date).days
            if delta < 0:
                cycle = (-delta) // 7
                anchor = inv.due_date + timedelta(days=cycle * 7)
                template = "subscription_past_due"
                subject = "NyumbaFlow subscription payment overdue"
            elif delta <= 3:
                anchor = inv.due_date
                template = "subscription_reminder"
                subject = "NyumbaFlow subscription payment due soon"
            else:
                continue
            key = f"subdun:{sub.id}:{inv.id}:{anchor.isoformat()}"
            existing = MessageLog.query.filter_by(idempotency_key=key).first()
            if existing is not None and existing.status != "failed":
                counts["skipped"] += 1
                continue
            body = (
                f"Invoice {inv.id} for KES {inv.amount_due} "
                f"({inv.period_start} to {inv.period_end}), due {inv.due_date}. "
                f"Pay via the platform PayBill using payment code {inv.payment_code}."
            )
            log = existing or MessageLog(
                landlord_id=sub.landlord_id, tenant_id=None, channel="email",
                template=template, recipient=landlord.email, status="queued",
                idempotency_key=key, body=body,
            )
            if existing is None:
                db.session.add(log)
            try:
                from sqlalchemy.exc import IntegrityError as _IE
                with db.session.begin_nested():
                    db.session.flush()
            except _IE:
                db.session.rollback()
                counts["skipped"] += 1
                continue
            sent = send_email(landlord.email, subject, body)
            log.status = "sent" if sent else "queued"
            log.error = None if sent else "SMTP not configured; queued for retry."
            counts["messages"] += 1
            counts[log.status] += 1
            db.session.commit()
    return counts
