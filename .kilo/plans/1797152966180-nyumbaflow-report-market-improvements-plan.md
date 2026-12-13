# NyumbaFlow — General Project Report & Market Improvement Plan

## 0. Decision & scope

- **Goal (confirmed by user):** Paid SaaS for Kenyan landlords / small property managers, ~1–100 units.
- **Refined decisions (confirmed 2026-12-13):**
  1. Collection: **PayBill C2B only in Phase 1**; STK Push deferred until paying customers validate demand (§9.3 superseded).
  2. Auto-post: **exact matches only** auto-post; partial/over/unknown → landlord review queue (§6 Phase 1.1).
  3. Messaging: **WhatsApp first, SMS fallback**, provider-agnostic interface; email receipts in parallel (§6 Phase 1.4).
  4. Pricing: **per-unit/month tiered**, free/trial small tier, billed via own PayBill; KES figures set from H3 interviews, not fixed here (§6 Phase 2.8).
  5. Hosting: single-region **managed cloud in a South-Africa region** (AWS af-south-1 / Azure South Africa North class), managed Postgres, containerized Flask, HTTPS, daily backups (§6 Phase 1.2).
- **In scope for this report:** codebase audit, product/market fit for that segment, prioritized improvements, risks, validation.
- **Out of scope unless re-decided:** tenant marketplace, national multi-currency expansion, agency-scale (100+) portfolio features, native mobile apps.
- **Evidence note:** Codebase findings verified by direct inspection (file:line cited). Live web/market search was attempted 2026-12-13 and returned HTTP 403, so market-demand claims below are framed as hypotheses to validate with customers, not as sourced 2026 statistics. Do not quote market sizes from this report externally.

## 1. What the project is today

NyumbaFlow (`backend/app.py:68`) is a rental-management / billing SaaS for Kenyan landlords: properties, units, tenants, leases, rent/utility/other invoicing, payments with allocations & receipts, financial/arrears reports, tenant statements, and Safaricom M-Pesa (Daraja) PayBill C2B integration. Currency defaults to KES (`backend/models.py:408`).

### Stack
- Backend: Flask 3.1.3, SQLAlchemy 2.1.4, Flask-Migrate/Alembic, Flask-JWT-Extended, PostgreSQL via psycopg 3 (`backend/requirements.txt:1-26`, `backend/app.py:28-35`).
- Frontend: React 19 + Vite 8, plain JSX/CSS — no TypeScript, no router (`frontend/package.json:13-31`, `frontend/src/App.jsx:4054-4093`).
- Dev proxy `/api -> 127.0.0.1:5000` (`frontend/vite.config.js:12-19`); no production serving/CORS setup.

## 2. Strengths to keep (verified)

1. **Real, unstubbed core:** No TODO/FIXME/NotImplementedError in app source. Auth, CRUD, lease lifecycle (`backend/leases.py:182,216`), invoice draft→issued→void (`backend/invoices.py:226,337`), monthly utility billing from meter readings × rates (`backend/utility_billing.py:279`), payment allocation + receipts (`backend/payments.py:228,420`), reports (`backend/reports.py:106,462`), and M-Pesa PayBill config/callback inbox (`backend/mpesa.py:317,442,490`) all have working implementations and tests.
2. **Financial integrity is above typical MVP level:** Money as `Numeric(12,2)`/`Decimal`; unique constraints on payments/allocations/idempotency keys (`backend/models.py:302-308,473-477,506-510`); non-negative/status check constraints (`backend/models.py:214,317-320,353-356`); `RESTRICT` deletes on financial FKs; transactional rollback on `IntegrityError`.
3. **Ownership isolation:** Landlord-only, `owner_id`-scoped endpoints with cross-landlord tests (`backend/authorization.py:7-17`, `backend/test_units.py:126`).
4. **Idempotency:** Payment allocation requests store idempotency key + response payload (`backend/models.py:482-511`) — correct pattern for money APIs.
5. **Test coverage (backend):** 16 pytest files incl. concurrency (`backend/test_utility_billing.py:516-537`) and mocked Daraja HTTP (`backend/test_mpesa_registration.py:149-153`).

## 3. Critical gaps — product

1. **M-Pesa money loop is half-closed (highest product risk):** Callbacks land in an inbox that is explicitly "never a financial posting" (`backend/models.py:661`, `backend/mpesa.py:504-508`). There is no auto-matching to tenants/invoices, no reconciliation workflow, and no STK Push initiation endpoint despite a `PaymentAttempt` model (`backend/models.py:545-601`). A landlord still manually records payments — the core promise of M-Pesa integration is unmet.
2. **No tenant self-service:** `Tenant` has no login credentials (`backend/models.py:218-231`). Tenants cannot view statements, pay, or receive reminders in-app. This limits retention/word-of-mouth and forces landlords to collect manually.
3. **`manager` role is dead:** DB allows it (`backend/models.py:21-24`) but registration rejects it 403 (`backend/auth.py:51-57`) and every landlord endpoint 403s managers (`backend/authorization.py:7-17`). Blocks the "small manager with staff" buyer.
4. **No lifecycle completeness:** No refresh tokens/password reset/email verification; no delete/cancel/void for properties, units, tenants, payments; no pagination convention (M-Pesa list hard-caps 200, `backend/mpesa.py:569`); tenant email globally unique — same person can't rent from two landlords (`backend/models.py:224`).
5. **No money-out / communication loop:** No receipts delivery (email/SMS/WhatsApp), no rent reminders/arrears notices, no deposit handling, no expense/maintenance tracking, no vacancies/listings. Reports exist but nothing acts on arrears automatically.

## 4. Critical gaps — engineering, security, operability

1. **Unauthenticated M-Pesa callbacks:** Anyone knowing a `configuration_id` can forge inbox rows (`backend/mpesa.py:490-538`); no Daraja signature/IP verification. Safe only because inbox never posts — this must be fixed *before* auto-posting (see §6 Phase 1).
2. **Production runnability:** `app.run(debug=True)` hardcoded (`backend/app.py:96`); no gunicorn/Docker/compose/CI; import-time app creation (`backend/app.py:91`); `flask-cors` in requirements (`backend/requirements.txt:6`) never initialized; no `.env.example` despite `.gitignore:14` whitelisting it; no backend README/run instructions; root README absent, frontend README is stock Vite (`frontend/README.md:1-16`).
3. **Security hardening missing:** No login rate-limiting/lockout (`backend/auth.py:95-149`); JWT in `sessionStorage` with no CSP (`frontend/src/api/client.js:6`); 1-hour JWTs with no revocation/refresh (`backend/app.py:40`); unauthenticated `/api/db-health` leaks DB status (`backend/app.py:64-86`).
4. **Frontend maintainability:** Single 4,113-line `App.jsx` with hand-rolled page-state routing, duplicated money helpers, and **zero tests for `App.jsx`** (only 2 Vitest files, 16 tests, cover extracted pages). Backend has no `pyproject.toml`/`pytest.ini`; `requirements.txt` has CRLF endings.
5. **Missing platform basics for paid SaaS:** No billing/subscription for NyumbaFlow itself, no audit log, no backups/observability/health-gated deploys, no OpenAPI docs.

## 5. Market fit assessment (Kenya, small landlords)

**Fit today:** Strong problem fit (rent collection, utility billing, arrears tracking are daily pains for 1–100-unit Kenyan landlords; KES + M-Pesa PayBill already modelled). Weak *willingness-to-pay* fit until the M-Pesa loop closes and arrears/reminder automation ships — those are the features a landlord pays monthly for; CRUD forms alone compete with spreadsheets/WhatsApp/books.

**Competitive frame to validate (not from live data — see §0):** incumbent property systems, generic accounting tools, M-Pesa till/PayBill statements, and manual agents/WhatsApp. NyumbaFlow's wedge should be: *utility billing accuracy + one-click monthly invoicing + M-Pesa reconciliation + arrears follow-up*, in KES, usable by a non-technical landlord on a phone.

**Hypotheses to test with 10–15 landlords before building Phase 2+:**
- H1: Auto-matched M-Pesa payments (no manual entry) is the #1 paid feature.
- H2: WhatsApp/SMS rent reminders + receipts matter more than a tenant portal app.
- H3: Per-unit pricing (e.g. KES/unit/month, PayBill-billed) beats flat tiers for 1–100 units.
- H4: Water/electricity sub-meter billing accuracy is a differentiator vs generic tools.

## 6. Prioritized improvement roadmap

### Phase 1 — Sellable core (do first, in order)
1. **Secure + close the PayBill loop (PayBill C2B only; no STK Push in Phase 1):**
   - Verify callbacks before trusting them: Daraja source verification (IP allowlist and/or signature where Daraja provides it), reject unverified rows entirely (do not inbox them).
   - Dedupe on unique `txn_code` per provider (idempotent re-delivery returns success without re-posting).
   - Match by the PayBill account reference → lease/tenant → oldest open issued invoice(s). Account-reference format to be specified by implementer and printed on invoices/statements; keep it short, unambiguous, and stable per lease.
   - **Auto-post rule (exact matches only):** auto-post via existing allocation flow (`backend/payments.py:228`, idempotency keys retained) iff verified + deduped + known reference + amount exactly equals total open balance of matched invoice(s). All other verified payments (partial, overpay, unknown reference, ambiguous lease) go to a landlord review queue with one-tap allocate/reject; nothing posts from the queue without an explicit landlord action recorded in audit log.
   - Manual payment recording remains as fallback. `PaymentAttempt`/STK Push stays unused until a later phase re-decides it.
   - Acceptance: forged-callback test rejected; duplicate callback posts once; exact match posts + receipt + statement updated; partial/unknown lands in queue unposted.
2. **Productionize (target: managed cloud, ZA region):** Replace `debug=True` (`backend/app.py:96`) with gunicorn + env config; Dockerfile/compose; managed Postgres with daily automated backups + restore test; HTTPS termination; CI (backend pytest + frontend lint/test/build); `.env.example`, README with run/deploy steps; initialize CORS for the deployed frontend origin only; gate `/api/db-health` behind auth or remove; structured logs + uptime check on `/api/health`.
3. **Account security basics:** Rate-limit login/register; password-reset email flow; short-lived access + rotating refresh tokens with revocation; CSP/security headers; move token handling decision (httpOnly cookie vs sessionStorage) documented with XSS tradeoff.
4. **Arrears & reminders (WhatsApp first, SMS fallback):** Provider-agnostic messaging interface (one aggregator at launch — verify current pricing/template rules at implementation; do not hardcode a vendor in code). WhatsApp templates for rent due / overdue / payment-received, SMS fallback when WhatsApp undeliverable or no opt-in, email receipts in parallel. Scheduled job + manual one-tap send from dashboard; arrears aging already in `backend/reports.py:462` — surface "you're owed KES X from N tenants". Record per-message cost/provider status; landlord-configurable reminder timing per property (reuse billing-settings pattern, `backend/billing_settings.py:49`). Opt-out handling required before enabling sends.

### Phase 2 — Retention & willingness to pay
5. **Tenant self-service (light, PayBill-based):** Magic-link/OTP portal (no password): view statement, download receipts, see balance due, and pay via the landlord's PayBill using the printed account reference. Reuses `GET /tenants/<id>/statement` (`backend/tenants.py:155`) behind a scoped token. Fix global tenant-email uniqueness → `(tenant_email, landlord)` scope. STK Push from the portal only if later re-decided.
6. **Activate staff roles:** Manager provisioning by landlord (invite → set password → scoped permissions: view/edit own landlord's portfolio only). Rework `get_current_landlord_id()` (`backend/authorization.py:7-17`) to resolve landlord-or-manager→landlord scope; add audit log of money actions.
7. **More of the landlord's month:** Deposits, expenses per property, maintenance requests log, vacancy tracker. Export invoices/arrears/reports to CSV/PDF. Email receipts.
8. **NyumbaFlow's own billing (per-unit/month tiered):** Price scales with billable units (active units under management), volume bands, free/trial small tier (≤5 units class), billed via its own PayBill (dogfood the same C2B matching). KES figures are an output of H3 interviews (§5), not fixed in this plan. Include grace/cancel states and dunning; free trial without card.

### Phase 3 — Scale & defensibility
9. **Frontend refactor:** Split `App.jsx` (4,113 lines) into routed pages (`react-router`) + feature components; migrate to TypeScript incrementally; add tests for payment/billing flows; mobile-first responsive pass (landlord on phone is the norm).
10. **Platform:** Pagination on all lists, OpenAPI spec, structured logging/metrics/backups, Alembic discipline in CI, soft-delete/void semantics instead of missing deletes, data-retention + Kenya Data Protection Act basics (consent, export/delete tenant data, breach process) — validate exact obligations with local counsel before launch.
11. **Integrations:** Bank statement import reconciliation, CRB/credit-check partnership only if landlord demand is proven, listing syndication only after retention is proven.

### Explicitly defer
Native iOS/Android apps (responsive web + WhatsApp first), multi-currency, 100+-unit agency features (approvals, portfolios), tenant marketplace/listings, auto bank payouts.

## 7. Risks & failure modes

- **Forged M-Pesa callbacks → fake payments:** Mitigated by Phase 1.1 verification (unverified rows rejected, never inboxed) + exact-match-only auto-post; partial/over/unknown payments never post without explicit landlord action in the review queue.
- **Duplicate postings:** Reuse `(payment_id,idempotency_key)` and callback dedupe constraints; extend concurrency tests.
- **Daraja downtime/config drift:** Registration failures must surface in UI (`backend/mpesa.py:442` path); queue retries; manual payment path must always work.
- **Churn from spreadsheet-grade UX:** Phase 3 frontend work is retention-critical, not cosmetic — schedule before Phase 2 breadth if churn signals appear.
- **Compliance:** Tenant PII + payment data; don't launch paid tiers until DPA basics + callback security are done.

## 8. Validation plan (for the implementing agent)

1. Backend: `pytest` green (needs test Postgres via env override, `backend/app.py:42-45`) including new tests for callback verification, dedupe, auto-match edge cases (wrong ref, over/underpay, duplicate callback), manager scoping.
2. Frontend: `npm run lint`, `npm test`, `npm run build` green; add tests for App-level payment flow.
3. Manual E2E on Daraja sandbox: register PayBill → simulate C2B validation/confirmation → match → post → receipt → statement reflects balance; forged-callback request rejected.
4. Customer validation: 10–15 landlord interviews against H1–H4 (§5) before Phase 2 spend; track activation = first auto-matched payment, not signup.
5. Production smoke: deployed health check, login rate-limit, reminder job dry-run.

## 9. Decisions log & remaining open items

Resolved 2026-12-13 (see §0): PayBill-only Phase 1, exact-match auto-post, WhatsApp-first/SMS-fallback, per-unit pricing, ZA managed hosting.

Remaining (non-blocking, decide at implementation time):
1. Messaging aggregator + per-message cost pass-through vs bundled — verify live pricing/template rules in Phase 1.4.
2. Exact KES per-unit price points — output of H3 interviews before Phase 2.8.
3. PayBill account-reference format — implementer specifies in Phase 1.1; must be printed on invoices/statements.
4. Kenya Data Protection Act specifics — confirm with local counsel before paid launch (§6 Phase 3.10).

## 10. Phase 1 execution order (for implementing agent)

1. Callback verification + dedupe + review queue + exact-match auto-post (§6.1) with tests.
2. Productionize: gunicorn/Docker/CI/backup-restore/CORS/health gating (§6.2).
3. Account security: rate-limiting, password reset, refresh-token revocation, CSP (§6.3).
4. Messaging interface + WhatsApp/SMS reminders + dashboard arrears surface (§6.4).
5. Validation per §8 (pytest/lint/test/build, Daraja sandbox E2E, forged-callback rejection, restore test).
6. Gate: 10–15 landlord interviews (H1–H4) before Phase 2 spend.
