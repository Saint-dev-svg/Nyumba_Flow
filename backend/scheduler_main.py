"""Scheduler Phase B3/M3: tick loop + CLI (stdlib only, no frameworks).

Run modes:
  python -m scheduler_main                # continuous loop (60s ticks)
  python -m scheduler_main run-once <job> [--date YYYY-MM-DD]

Design: a plain Python process separate from Gunicorn workers. Each
tick computes due occurrences in Africa/Nairobi and delegates to
scheduler_jobs.run_registered_job (advisory lock + JobRun claim +
crash recovery live there). Catch-up is inherent: loop ticks are
daily-occurring, so a process that was down at the scheduled time
executes on its next tick after restart; business services are
idempotent, so re-runs only fill gaps. SIGTERM/SIGINT set a stop
event — the loop finishes the current tick's jobs, then exits.
"""
import argparse
import json
import logging
import signal
import sys
import threading
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from scheduler_jobs import JOB_REGISTRY, run_registered_job

logger = logging.getLogger("nyumbaflow.scheduler")
BUSINESS_TIMEZONE = ZoneInfo("Africa/Nairobi")

# (job_name, earliest local time, occurrence-date rule)
# occurrence rule: "today" (daily) or "month_start" (one occurrence per
# calendar month; attempted daily after its time so a failed/missed
# 1st-of-month run is retried until it succeeds).
JOB_SCHEDULE = [
    ("message-outbox", time(0, 0), "today"),
    ("monthly-drafts", time(0, 5), "today"),
    ("subscription-invoices", time(0, 10), "month_start"),
    ("subscription-lifecycle", time(0, 15), "today"),
    ("subscription-dunning", time(9, 30), "today"),
    ("rent-due-reminders", time(8, 0), "today"),
    ("arrears-reminders", time(9, 0), "today"),
]


def due_occurrences(now):
    """(job_name, scheduled_for) pairs due at aware datetime ``now``."""
    local = now.astimezone(BUSINESS_TIMEZONE)
    today = local.date()
    due = []
    for job_name, earliest, rule in JOB_SCHEDULE:
        if local.time() < earliest:
            continue
        occurrence = today if rule == "today" else today.replace(day=1)
        due.append((job_name, occurrence))
    return due


def run_tick(now=None):
    """Execute all jobs due at ``now``; return list of result dicts."""
    now = now or datetime.now(BUSINESS_TIMEZONE)
    results = []
    for job_name, scheduled_for in due_occurrences(now):
        try:
            result = run_registered_job(job_name, scheduled_for)
            entry = {"job": job_name, "scheduled_for": scheduled_for.isoformat(),
                     "outcome": result.outcome, "counts": result.counts}
        except Exception as exc:  # runner already recorded the failure
            logger.exception("Scheduled job %s failed", job_name)
            entry = {"job": job_name, "scheduled_for": scheduled_for.isoformat(),
                     "outcome": "failed", "error": str(exc)[:300]}
        logger.info("tick result: %s", entry)
        results.append(entry)
    return results


def run_loop(stop_event=None, now_fn=None, tick_seconds=60, max_ticks=None):
    """Continuous tick loop. Returns when stop_event is set or max_ticks hits."""
    stop_event = stop_event or threading.Event()
    now_fn = now_fn or (lambda: datetime.now(BUSINESS_TIMEZONE))
    ticks = 0
    while not stop_event.is_set():
        run_tick(now_fn())
        ticks += 1
        if max_ticks is not None and ticks >= max_ticks:
            break
        stop_event.wait(tick_seconds)
    return ticks


def _parse_date(value):
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"Invalid date {value!r}, expected YYYY-MM-DD")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="scheduler_main")
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("loop", help="run the continuous tick loop (default)")
    sub.add_parser("status", help="print recent job runs and outbox backlog counts")
    run_once = sub.add_parser("run-once", help="execute one job occurrence and exit")
    run_once.add_argument("job", choices=sorted(JOB_REGISTRY))
    run_once.add_argument("--date", type=_parse_date, default=None,
                          help="business date (default: today in Africa/Nairobi)")
    args = parser.parse_args(argv)

    from app import create_app
    app = create_app()
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s %(message)s")
    with app.app_context():
        if args.command == "status":
            from models import MessageLog, ScheduledJobRun
            recent = (
                ScheduledJobRun.query.order_by(ScheduledJobRun.created_at.desc())
                .limit(10).all()
            )
            backlog = {}
            for status in ("queued", "failed"):
                backlog[status] = MessageLog.query.filter_by(status=status).count()
            print(json.dumps({
                "recent_runs": [{
                    "job": r.job_name, "scheduled_for": r.scheduled_for.isoformat(),
                    "status": r.status, "started_at": r.started_at.isoformat() if r.started_at else None,
                    "finished_at": r.finished_at.isoformat() if r.finished_at else None,
                    "counts": r.counts, "error": r.error,
                } for r in recent],
                "message_backlog": backlog,
            }, indent=2))
            return 0
        if args.command == "run-once":
            business_date = args.date or datetime.now(BUSINESS_TIMEZONE).date()
            # Monthly subscription occurrence is keyed by its period start.
            scheduled_for = business_date
            if args.job == "subscription-invoices":
                scheduled_for = business_date.replace(day=1)
            try:
                result = run_registered_job(args.job, scheduled_for)
            except Exception as exc:
                print(json.dumps({"outcome": "failed", "error": str(exc)[:300]}))
                return 1
            print(json.dumps({"job": args.job, "scheduled_for": scheduled_for.isoformat(),
                              "outcome": result.outcome, "counts": result.counts}))
            return 0

        stop_event = threading.Event()

        def _stop(_signum, _frame):
            stop_event.set()

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)
        logger.info("Scheduler loop starting (tick=%ss, tz=%s)", 60, BUSINESS_TIMEZONE)
        run_loop(stop_event=stop_event)
        logger.info("Scheduler loop stopped")
        return 0


if __name__ == "__main__":
    sys.exit(main())
