# M8 — Deployment & Launch Hardening Plan (from read-only audit @ `3c2723b`)

Baseline: `main` @3c2723b, 391 backend + 24 frontend tests green, migration head `d4e5f6a7b8c9`. Closed paid pilot = 3–10 landlords. Classifications: **IT** implemented+tested · **INO** implemented, not operationally verified · **MISSING** · **EXT** external dependency.

## A. Actual current architecture
Compose: `db` (postgres:16, volume `pgdata`, healthcheck, no published ports) → `backend` (gunicorn 2 workers, migrates on boot, no published ports, `env_file .env`, appnet) → `frontend` (nginx, only published port `${FRONTEND_PORT:-80}:80`, static IP 172.28.10.10, proxies `/api/` to backend). No scheduler service (loop exists in code, unwired in deployment). No TLS anywhere in-repo (nginx `:80` plain HTTP). Flask app-factory with JWT, CORS-restricted, security headers, startup guards (MPESA_ALLOW_UNVERIFIED fail-closed). Scheduler: 6 registered jobs + loop + run-once CLI (`scheduler_main.py`), advisory locks + JobRun history (B2).

## B. Findings by area

### 1. Deployment architecture — PARTIAL/INO
- ✅ Network isolation: private appnet, only frontend port published, backend/db unreachable from host except via nginx. Static nginx IP keeps trusted-proxy config stable across recreations.
- ❌ **No scheduler service** in Compose — jobs never run unattended in the shipped topology (MISSING for deployment; loop code exists).
- ❌ No TLS in-repo (MISSING — requires external terminator or nginx 443; Daraja callbacks also need public HTTPS).
- ❌ No `restart:` policies, resource limits, log rotation, backend/frontend healthchecks (only db) — containers won't self-heal; `docker compose up` on host loss = downtime until manual restart.
- ❌ Dockerfiles: root user, unpinned bases (`python:3.12-slim`, `nginx:alpine`), no `.dockerignore` (frontend `COPY . .` can bake host `node_modules` over the `npm ci` layer — NEEDS validation on a Docker host), gunicorn duplicated, test deps in prod image.
- ⚠️ Backend entrypoint runs `flask db upgrade` on every start — fine single-instance; must document/avoid multi-instance races.
- ⚠️ `env_file: .env` hard-fails if absent; DB creds default `postgres/postgres` in compose interpolation if env unset.

### 2. Application security — PARTIAL (strong core, deployment gaps)
- ✅ AuthN/Z: hashed passwords (min 12), JWT access+refresh with token_version revocation, landlord-scoped everything, subscription gate, trusted-proxy-aware callback verification, startup fail-closed on unverified callbacks, CORS allowlist-only, CSP/nosniff/frame headers.
- ❌ **Placeholder secrets accepted**: app only checks JWT non-empty (`app.py:72-73`); `.env.example` defaults `change-me` for JWT/DB would boot silently.
- ❌ **Rate limiting is per-process in-memory** (`rate_limit.py`) with gunicorn `--workers 2` → effective limits ≈2× and reset on restart; register keyed on `remote_addr` = shared proxy IP behind nginx (global 20/hr budget); no limits on portal-token endpoints, callbacks, messaging sends, manager creation; no `Retry-After`.
- ⚠️ Tokens in sessionStorage (XSS-accessible; CSP mitigates) — httpOnly-cookie migration deferred decision.
- ⚠️ nginx adds no security/rate headers for static content (API headers come from Flask); no request-size limit (`MAX_CONTENT_LENGTH` unset); no nginx `limit_req`.
- ✅ Daraja callback security: verify-first, enumeration-closed, dedupe, AND factors, never inboxed unverified (Milestone A + tests).

### 3. Backups/DR — MISSING (doc only)
- Only `README.md:6`: "enable daily backups + periodically test restore (provider console)". No `pg_dump` automation, no retention/RPO/RTO, no off-host copy, no restore runbook, **restore never tested**. Compose volume is host-local — host loss = total data loss if self-hosted.

### 4. Observability — PARTIAL/MISSING
- ✅ `/api/health` (static) + gated `/api/db-health`; JobRun history in DB (counts/errors); MessageLog delivery states; Daraja registration diagnostics are sanitized.
- ❌ No structured logging config in Flask app (only scheduler `basicConfig`), no request IDs, no log levels via env, no metrics endpoint, no alerting/uptime checks, no error tracking (frontend has no error boundary). Backlog/failed-callback visibility is DB-query-only (no operator API/UI for JobRuns or outbox age).
- ⚠️ `_deliver` error strings (`str(exc)[:500]`) can embed webhook URLs — keep secrets out of URLs.

### 5. API & performance — PARTIAL
- ❌ **No pagination anywhere**: primary lists are unbounded `.all()` (properties, invoices, payments, leases, tenants, managers…); only Mpesa transactions/message-logs silently cap at 200 (data truncation risk, no cursor/total).
- ❌ No OpenAPI/spec.
- ✅ DB constraints/indexes broadly strong (61 constraints); single-query scoped lists mostly (no classic backend N+1 hotspots found; frontend Overview does per-property unit fetches — bounded by landlord size).
- ❌ No request-size limits; CSV exports unbounded (pilot-scale OK).
- Frontend production delivery via nginx static + SPA fallback ✅ INO (never served via compose in evidence).

### 6. Privacy/Kenyan compliance — MISSING (documentation/process)
- No privacy notice, consent records, retention/deletion policy, DSAR (access/correction/erasure) endpoints/procedure, processor register, ODPC applicability assessment, or breach-response runbook anywhere in repo (grep: only README backup line). Tenant PII + payment data make DPA duties real (lawful basis, minimization, security measures, breach notification timelines) — **legal review required; documentation alone ≠ compliance** (EXT: counsel).
- Data minimization today is decent (national_id last4 only, no tenant passwords) but retention is indefinite by default.

### 7. Payment operations — PARTIAL/INO
- ✅ Landlord PayBill C2B: sandbox+production gated URLs, verified inbox, dedupe, exact-match auto-post with locking (M1), review queue + assignment recovery, callback security tests.
- ✅ Platform subscription PayBill: separate callbacks table/endpoints, claim-by-verified-callback activation, audited manual reconciliation distinguished (`payment_verified=false`).
- ❌ **Zero real external testing**: no sandbox round-trip ever executed against Safaricom (all provider HTTP mocked in tests); no production credentials/app/PayBill approval; `PLATFORM_PAYBILL_SHORTCODE` unset → platform instructions hidden, callbacks return "not configured".
- ❌ No reconciliation job (Daraja transaction-status query needs initiator RSA credential — deferred with reason), no reversal handling (documented), no operator visibility UI for unmatched platform callbacks (DB/API only).

### 8. Closed pilot readiness
**Verdict: NOT YET — close but not safe.** A 3–10 landlord pilot with manual ops (you run migrations, watch logs/DB, trigger scheduler manually) is feasible *after* Stage 1–2 below. Unattended operation today would silently never run reminders/invoices and risks unrecoverable data loss on host failure.

## C. Critical blockers before closed paid pilot (ordered)
1. **Scheduler not deployed** — reminders/invoices/subscription jobs never fire unattended.
2. **No tested backup/restore** — single-host volume is the only copy of pilot financial data.
3. **No TLS in deployment path** — credentials/tokens traverse HTTP if exposed as-is (or undefined external terminator).
4. **Placeholder-secret acceptance** — shipped defaults boot silently.
5. **No operator visibility** — you cannot see job failures/backlog/unmatched callbacks without DB access.
6. **Rate-limit reality gap** — login/register limits are ~2× intended (2 workers) and register is globally shared behind nginx.

## D. Required before public launch (beyond pilot)
Live Daraja production approval + sandbox→production round trip evidence, platform PayBill credentials + owner shortcode flow, indicator dashboards/alerting/Sentry-class error tracking, Redis-backed rate limiting, pagination + OpenAPI, DPA compliance package (notices, retention/deletion, DSAR procedure, breach runbook, processor records), httpOnly-cookie decision, load/perf sanity at 100-unit landlords, restore drill with timed RPO/RTO, status page/incident comms mini-runbook.

## E. Recommended M8 stages (dependency-ordered)
1. **Deploy topology completion:** scheduler Compose service (same image, `python -m scheduler_main`, depends_on db healthy, **no** migration command — backend owns upgrades, appnet, no ports, restart unless-stopped); backend/frontend `restart: unless-stopped` + healthchecks (`/api/health`); `.dockerignore` (root/backend/frontend), non-root users, pin base digests/tags, drop pytest toolchain from prod image (multi-stage or requirements split), log rotation (`logging` driver json-file max-size), resource limits (mem/cpu). *Migration:* none. *Tests:* `docker compose config` clean, service health, scheduler container executes a due job occurrence in staging compose.
2. **Configuration fail-fast:** boot-time validation — reject placeholder JWT/DB secrets (`change-me`), require `MPESA_ENVIRONMENT ∈ {sandbox,production}` at startup (not just call time), require callback verification configured in production profile (allowlist or secret) with clear error, validate `SUBSCRIPTION_PRICE_PER_UNIT_KES` at boot. *Tests:* boot matrix (placeholder/invalid/missing → refuse; valid → boots).
3. **TLS & edge:** choose terminator (recommended for cost: cloud LB or host nginx/Caddy terminating 443 → frontend:80, HSTS, redirect; document XFF/trusted-proxy outcome — the LB becomes a trusted hop: update Stage B logic or terminate *at* frontend nginx to preserve single-proxy assumption). nginx hardening: `limit_req` on `/api/auth/`, client body size, gzip, static security headers. *Tests:* TLS handshake + HSTS header check, callback verification still passes through terminator in staging.
4. **Backups & restore drill:** scheduled `pg_dump` (nightly, compressed, encrypted at rest if object store) to off-host storage (S3-compatible lifecycle: 7 daily/4 weekly), restore runbook + **timed drill on staging** (dump→wipe→restore→smoke: login, invoice list, health). Document RPO ≤24h / RTO target. *External:* object storage account.
5. **Observability:** structured JSON logging (request-id middleware, redaction denylist: tokens/secrets/MSISDN), `LOG_LEVEL` env, JobRun/outbox-backlog operator API (landlord-scoped messages exists; add platform ops summary via CLI/`run-once` report or simple authenticated admin endpoint — decision), uptime alert on `/api/health` + dead-scheduler detection (no successful job run in 26h → alert), frontend error boundary. *Tests:* log redaction unit tests, health/alert wiring smoke.
6. **Rate limiting done right:** move `rate_limit.py` store to Redis (small managed/single container) behind same interface; key register by IP+email-hash behind trusted proxy (use X-Real-IP only from trusted peer); add `Retry-After`; throttle portal-token presentation + callback endpoints at nginx. *Dependency:* Redis service in compose. *Tests:* cross-process limit enforcement (two app instances share budget).
7. **API completeness:** pagination (`?page=&per_page=` capped 100, envelope `{items,total,page,per_page}`) on all list endpoints incl. replacing silent 200-caps; OpenAPI generation (spectree/marshmallow-free minimal: hand-written spec for pilot-critical routes first); `MAX_CONTENT_LENGTH`; index review for created_at/order columns on hot lists. *Tests:* pagination boundaries, cap behavior.
8. **Privacy package (with counsel):** privacy notice page + consent capture at registration/tenant creation, retention schedule + deletion/anonymization job for closed accounts, DSAR procedure doc + tenant export endpoint (landlord-side bundle), breach runbook (72h ODPC/data-subject notification assessment), processor register (hosting, messaging, Safaricom), ODPC registration applicability opinion. *External:* legal review.

## F. Acceptance criteria (per stage)
1. `docker compose up` on fresh host: all healthy, scheduler executes due jobs unattended, backend/db ports unpublished. 2. Misconfigured env refuses boot with named variable; valid env boots. 3. HTTPS-only public access, HSTS present, Daraja callback verifies through terminator. 4. Restore drill completed within RTO with checksum-verified dump ≤24h old. 5. Failed job/outbox backlog visible without DB access; alert fires in drill. 6. Login/register limits enforced identically across workers (test with 2 instances). 7. Lists paginate without truncation; OpenAPI validates against live routes. 8. Counsel-reviewed notices/runbooks linked in-app; deletion drill removes a test tenant's PII.

## G. Operational drills before onboarding landlords
Backup→restore drill (Stage 4); scheduler-kill/restart catch-up drill; forged-callback drill (403 + no inbox row); provider-outage drill (webhook down → queued → flush delivers); DB-host-loss tabletop (restore from off-host dump); secret-rotation drill (JWT + Daraja secret); pilot go/no-go checklist sign-off.

## H. Explicitly deferred
STK Push, caretaker role, granular manager permissions, full App.jsx router/TS split, dark mode, native apps, multi-currency, multi-region/HA (single-region ZA managed Postgres per plan), Redis only if Stage 6 approved (else document per-process limits as accepted pilot risk), automated Daraja reversal handling.

## Decisions requiring your approval
1. **TLS terminator choice:** external LB (simpler certs, adds trusted hop — requires forwarded-chain revisit) vs terminate at nginx (preserves single-proxy assumption, cert automation needed).
2. **Rate-limit store:** add Redis container (recommended) vs accept per-process limits for pilot with inflated thresholds.
3. **Backup target:** managed Postgres snapshots (provider console) vs self-managed `pg_dump` to S3-compatible storage (recommended for portability) — cost/ops tradeoff.
4. **Scheduler deployment coupling:** scheduler service in same Compose (recommended) vs host cron/systemd invoking `run-once`.
