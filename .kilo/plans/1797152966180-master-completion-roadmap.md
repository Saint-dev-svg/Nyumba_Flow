# NyumbaFlow — Master Completion Roadmap (to production SaaS)

**Baseline (verified):** branch `main` @ `7dcbb7e`, clean tree; single migration head `f1a2b3c4d5e6` (13 linear migrations); backend 328 tests passing, frontend 16 passing (2 files). **First milestone: closed paid pilot** (3–10 landlords) → public launch hardening. Stack unchanged (Flask/SQLAlchemy/Postgres, React/Vite, Docker/nginx; KES, Africa/Nairobi).

## Module status (A–N)

| Module | Status | Key evidence / gaps |
|---|---|---|
| A Auth/users | PARTIAL | Refresh/reset/revocation-rate-limit done (`auth.py`, `authorization.py`). Missing: caretaker role; manager = full landlord-equivalent (no granularity); refresh not true rotation (old refresh replayable 30d); no email verification; audit actor lost for managers (`mpesa.py:719,740`); tokens in sessionStorage; in-memory rate limiter (per-worker; register keys on shared proxy IP) |
| B Property/unit | PARTIAL | Create/list only — **no edit/deactivate/delete** (`properties.py`, `units.py`); `Unit.is_active` untoggleable via API yet gates billing/vacancies |
| C Tenant/lease | PARTIAL | CRUD+activate/end solid; no lease edit/delete; tenant `whatsapp_enabled`/`messaging_opt_out` not writable via API (`tenants.py:18-23`) |
| D Billing/invoices | PARTIAL, DEFECTIVE edges | Lifecycle + dedupe strong; **void status unreachable** (no endpoint/UI); reading lock-in after any invoice incl. void (`utility_billing.py:223-230`); no proration; manual period not checked vs lease term; zero-amount drafts issuable; issue allowed after lease ended |
| E Utilities | PARTIAL/DEFECTIVE | **Missing reading blocks rent draft too** (`utility_billing.py:358-385`, scheduler inherits); previous-reading continuity not chained; manual rent path bypasses reading check (asymmetry) |
| F Payments/M-Pesa | PARTIAL/DEFECTIVE | Allocation engine strong (locks+idempotency). Weak: manual recording has **no idempotency/reference dedupe** (`payments.py:160-225`) → duplicate cash; no reversal/unallocate; Daraja auto-post/review paths allocate **without row locks** (over-allocation race, `mpesa.py:275-305,669-725`); exception-queue money is reject-only dead-end (`mpesa.py:680`); sandbox-only, no STK initiation (`PaymentAttempt` orphan) |
| G Arrears | PARTIAL | Reports + selection solid; manual reminder sends have no idempotency keys; no cadence settings; WhatsApp unreachable in prod (see C) |
| H Tenant portal | PARTIAL | Token portal works; raw token returned in invite API response (`tenant_portal.py:118-121`); no revocation/supersession; balance calc diverges from landlord reports (payer filter, `:58-61`); multi-lease PayBill pick unordered; commit-on-GET; no maintenance submission, in-portal payment is instructions-only |
| I Expenses/reports | PARTIAL | Financial+arrears reports strong (snapshot tx, payer-filtered); **expenses absent from P&L** (never imported in `reports.py`); no occupancy rate; no PDF; CSV only in Operations |
| J Maintenance/ops | PARTIAL/DEFECTIVE | Create accepts raw `unit_id`/`tenant_id` with **no ownership check** (`operations.py:186-192`) — cross-landlord attachment hole; no assignment/attachments/notifications; deposits status-only (apply/refund move no money); UI has no create forms |
| K Messaging | PARTIAL/DEFECTIVE | Claim-first idempotency + failed-retry good; without webhook `queued` is terminal silent sink (no outbox); manual endpoints keyless; no live provider configured |
| L Subscription | DEFECTIVE | **Self-certified payment**: `POST .../pay` activates on caller-typed exact amount (`billing.py:142-173`); **no-row = never gated** (`authorization.py:18-20`); void invoices payable; reference non-unique; no cancel/reactivate; price placeholder KES 50 silently defaulted; concurrent generate 500s |
| M Scheduler | PARTIAL | Runner/locks/recovery/registry complete+tested (`scheduler_jobs.py`); **nothing invokes it** (no loop/CLI/compose service); job occurrence marked succeeded despite per-landlord failures (terminal skip); jobs bypass subscription gate; drafts never auto-issued (by design) |
| N Frontend/UX | PARTIAL | Core landlord flow built with strong validation; **no sign-up or password-reset UI**; `App.jsx` 4,161-line monolith, no router/TS; **App.jsx wholly untested**; Mpesa inbox read-only (no process action, hardcodes "Unverified" in list); arrears bulk-send ignores property filter, no confirm; Subscription page pay flow is a textual dead end; 1 pre-existing lint error |

## Critical defects & risks (priority order)
1. **Subscription self-certification + no-row gate bypass** (`billing.py:142-173`, `authorization.py:18-20`) — free activation; blocks any paid public launch (pilot workaround: bill manually outside app, disable in-app pay or admin-verify references).
2. **Manual payment duplication** (`payments.py:193-220`) — retried POST or manual-vs-Daraja double entry double-counts cash.
3. **Daraja auto-post/review over-allocation race** (`mpesa.py:275-305,669-725`) — no locks/balance re-check unlike manual allocation; review-allocate can race reject.
4. **Maintenance cross-landlord FK hole** (`operations.py:186-192`) — cheap fix, do first.
5. **Missing-reading blocks rent** (`utility_billing.py:358-385`) — silent arrears accrual; product decision in M1.
6. **CI cannot bootstrap fresh DB** (`.github/workflows/ci.yml` — no migration step) — CI is illusory until fixed (M1 quick win).
7. Refresh-token replay (no rotation invalidation), portal token disclosure/no revocation, WhatsApp/opt-out unwritable (reminders silently SMS-only), exception-queue money dead-end.

## Milestones (dependency-ordered)

### M1 — Correctness, isolation & financial-safety fixes · Complexity: Medium
- **Objective:** eliminate money/isolation defects before any real tenant money flows.
- **Work:** ownership-check maintenance `unit_id`/`tenant_id` (property-scoped); manual payment idempotency (`Idempotency-Key` optional→required on create + unique `(reference)` warning/dedupe policy); lock charges+recheck balances in Daraja auto-post & review-allocate (reuse `payments.py` locking pattern), make review-allocate retry replay stored response; exception-queue recovery path (assign lease manually then allocate); decouple rent draft from utilities when reading missing (create rent, report utilities needs-reading) incl. scheduler counts; refine reading lock-in (allow reading edit while *draft* exists / exclude void); invoice `void` endpoint + block issuing ended-lease drafts; interim subscription hardening (create trial row at registration, reject paying void invoices, unique reference, admin-verified payment flag until M7); fix CI DB bootstrap (`flask db upgrade` step) + frontend lint in CI.
- **Files:** `backend/operations.py, payments.py, mpesa.py, utility_billing.py, billing.py, authorization.py, invoices.py, app.py(auth register)`, `.github/workflows/ci.yml`; tests in matching `test_*.py`.
- **DB/migration:** payment `idempotency_key` column (nullable→backfill none) + unique `(tenant_id, reference)` partial index where reference present (decide); subscription trial backfill for existing landlords. One migration.
- **Security:** manager money actions audited with real actor id.
- **Tests:** concurrent Daraja auto-post (two TransIDs, one balance), manual payment duplicate POST replay, maintenance foreign FK 404/400, missing-reading rent-created, void lifecycle, subscription void-pay rejected.
- **Acceptance:** no duplicate cash path remains; concurrent callbacks cannot over-allocate; CI green from empty DB. **DoD:** full suite green + CI proven on fresh DB.

### M2 — Core workflow completion · Complexity: Medium
- **Objective:** landlords can run the full month in-app without API workarounds.
- **Work:** property/unit edit + activate/deactivate (toggles `is_active` consumers: billing, vacancies, billable units); lease edit (rent/dates with overlap re-checks); tenant PATCH accepts `whatsapp_enabled`/`messaging_opt_out`; portal: supersede/revoke invitations, stop returning raw token to managers (landlord-only invite + audit), fix balance payer-filter parity, deterministic PayBill lease choice, tenant maintenance submission; reference printed on invoices/statements (unit number) in UI.
- **Files:** `properties.py, units.py, leases.py, tenants.py, tenant_portal.py, models.py` (+migration for portal revoked/superseded fields if needed), frontend `App.jsx` tenant/lease/property sections + `TenantPortal.jsx`.
- **Tests:** deactivated unit excluded from generation/vacancies; portal token revocation; balance parity vs landlord statement.
- **Acceptance:** every current API-only workaround reachable in UI; WhatsApp/opt-out settable.

### M3 — Scheduler loop & manual triggering · Complexity: Medium
- **Objective:** registered jobs actually run unattended, safely.
- **Work:** `python -m scheduler` entrypoint in `scheduler_jobs.py` (or `scheduler_main.py`): app-context, 60s Nairobi-aware tick, `run-once <job> [--date]` CLI, graceful shutdown (SIGTERM between jobs), per-job try/except (one job's failure doesn't block others), occurrence-date derivation per job cadence (monthly-drafts daily sweep, arrears daily, subscription monthly 1st). Fix "succeeded despite landlord failures" semantics: occurrence succeeds only if failed_landlords==0 else `failed` (retryable next tick, idempotent services make re-run safe). Job functions must respect subscription gate for *sending* (reminders) — drafts for blocked landlords: decide (recommend: still draft, reminders suppressed when gate blocks).
- **Files:** `backend/scheduler_jobs.py`, new `backend/scheduler_main.py` (or `__main__`), `backend/app.py` (no loop in web process), tests `test_scheduler_b3.py`.
- **DB:** none (B1 tables reused).
- **Tests:** tick scheduling math (Nairobi boundaries), run-once CLI, shutdown between jobs, landlord-failure → occurrence failed → retry converges.
- **Acceptance:** `docker compose run scheduler run-once arrears-reminders` executes end-to-end; loop mode documented. **DoD:** jobs run unattended for a simulated missed day (catch-up).

### M4 — Financial reporting & operations completeness · Complexity: Medium
- **Objective:** trustworthy P&L/occupancy picture; collected vs billed clearly separated.
- **Work:** expenses into financial report (income collected vs billed vs outstanding already separated — add expense totals + net operating income per property/month); occupancy rate endpoint (active units denominator, date-aware leases); expense category enum/validation; deposit apply→allocation linkage decision; scoped CSV export on Financial/Arrears/Payments/Invoices; PDF via print CSS first (no new dep) before server PDF.
- **Files:** `reports.py, operations.py, models.py` (+migration if category enum), frontend Financial/Arrears pages.
- **Tests:** P&L numbers vs fixtures incl. partially paid; occupancy boundaries.
- **Acceptance:** landlord can answer "profit this month / occupancy / who owes" from UI alone.

### M5 — Live integrations: Daraja production & messaging delivery · Complexity: High
- **Objective:** real money movement + real message delivery, proven in sandbox first.
- **Work:** production OAuth/registration URLs gated by `MPESA_ENVIRONMENT` (sandbox default retained), go-live checklist (Safaricom app, PayBill, callback IPs allowlist, TLS endpoint), sandbox E2E script runbook; transaction status reconciliation job/query; messaging: pick aggregator, implement webhook contract incl. provider idempotency key passthrough, **outbox semantics for `queued`** (queued = pending flush job, not terminal), delivery webhooks/status polling, per-landlord reminder cadence settings.
- **STK Push (separate assessment, deferred):** requires initiation endpoint on orphan `PaymentAttempt`, phone-number validation/consent, distinct STK callback handling, timeout/status polling, idempotent checkout IDs. **Recommendation: defer until pilot evidence shows PayBill friction** — C2B + reminders cover the wedge; STK adds a second callback surface to secure.
- **Files:** `mpesa_oauth.py, mpesa_registration.py, mpesa.py, messaging.py, scheduler_jobs.py` (reconciliation job), `.env.example`, README runbook.
- **DB:** possibly `PaymentAttempt` activation (no schema change needed initially).
- **Tests:** sandbox E2E (manual, documented), callback from real Daraja source IPs in staging, queued-flush retry tests.
- **Acceptance:** live-mode code path reviewed; sandbox round-trip register→pay→callback→receipt demonstrated; no manual payment ever labeled provider-verified.

### M6 — Frontend completion & refactor · Complexity: High
- **Objective:** polished, tested, maintainable UI.
- **Work:** split `App.jsx` page-by-page into routed components (keep visual design), sign-up + password-reset pages, portal-invite UI, receipt/invoice email actions, invoice void/edit-draft, Mpesa inbox process actions (match/allocate/reject in UI), Operations create forms + loading/empty states, Subscription page real pay instructions, arrears bulk-send respects property filter + confirm dialog, single-flight token refresh + request timeouts, copy-pasted money helpers extracted, a11y (skip-link, focus-on-navigate, drawer trap). Fix lint error; add lint to CI.
- **Files:** `frontend/src/App.jsx` (incremental), new page modules, `api/client.js`, `auth/AuthContext.jsx`, `*.test.jsx` per page.
- **Tests:** component tests per extracted page (payments/allocations priority), client refresh tests; build green.
- **Acceptance:** no page is a dead end; every backend workflow reachable; lint clean.

### M7 — SaaS subscription completeness · Complexity: High
- **Objective:** NyumbaFlow can charge for itself, verifiably.
- **Work:** pricing config (plans vs per-unit bands — validate in pilot), trial creation at registration (from M1 interim), **PayBill auto-matching for own subscriptions** (reuse Daraja callback dedupe/matching on a platform PayBill config), remove/gate self-certified pay endpoint (admin-only verification path), cancel/reactivate endpoints, past_due transitions + dunning reminders via scheduler, subscription admin views, price-change propagation rules.
- **Files:** `billing.py, authorization.py, mpesa.py` (platform config matching), `scheduler_jobs.py`, frontend `SubscriptionPage.jsx`.
- **DB:** plan/price fields if bands adopted; migration accordingly.
- **Acceptance:** subscription activates only on verified payment; blocked landlords gated within grace rules; pilot pricing validated by ≥1 paying renewal.

### M8 — Deployment, observability & launch hardening · Complexity: High
- **Objective:** public-launch operability.
- **Work:** scheduler Compose service (built on M3 loop; no `db upgrade` duplication — backend owns migrations, scheduler waits for DB health), TLS termination decision (LB vs nginx 443+HSTS), pinned-IP verification on host, Docker hardening (`.dockerignore`×3, non-root, healthchecks, restart policies, digest pins, split dev deps from prod image), structured JSON logging + request ids, metrics/uptime alerting, error tracking, backup automation + **tested restore drill** with RPO/RTO, Redis-backed rate limiting (+`Retry-After`, portal/messaging limits), pagination + OpenAPI on list endpoints, placeholder-secret startup rejection, DPA basics (consent records, retention, export/delete tenant data, breach runbook) with counsel, pilot→launch checklist.
- **Files:** `docker-compose.yml`, Dockerfiles, `nginx.conf`, `app.py` (logging), `rate_limit.py`, all list endpoints, README/runbooks.
- **Acceptance:** fresh-host deploy from docs; restore drill timed; alerts fire on health failure; public launch gate review signed.

## Launch tiers
- **Essential for closed pilot:** M1 (money/isolation defects or documented workarounds), M2 invite/opt-out basics, M3 loop (or manual endpoints with ops discipline), M5 sandbox E2E, M8 CI/backup basics. Subscription billed manually outside app acceptable.
- **Essential for public launch:** all milestones' core items — live Daraja (M5), verified subscription payment (M7), TLS/backups/monitoring (M8), frontend completion (M6).
- **Deferrable:** STK Push, caretaker role, granular manager permissions, PDF server generation, occupancy/metals beyond M4 basics, bank reconciliation, native apps, multi-currency.

## Decisions still requiring approval
1. Rent-draft decoupling when meter reading missing (M1 recommendation: create rent, flag utilities).
2. Reminder cadence (daily arrears per occurrence-key, M3) and messaging provider choice (M5).
3. Pricing model validation approach in pilot (M7).
4. TLS termination point (M8) and scheduler cadence times (M3).

## Architecture recommendation (keep current stack)
Monolith Flask modular blueprints + extracted services (Phase A pattern), separate scheduler container reusing services, Postgres as lock/dedupe backbone (advisory locks, unique constraints, JobRun history), nginx frontend as sole entry point with pinned IP, synthetic monolith frontend split incrementally. No new frameworks/services beyond optional Redis (rate limiting) and the chosen messaging aggregator.
