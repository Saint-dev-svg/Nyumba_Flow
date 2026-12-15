# NyumbaFlow
Kenyan KES rental/billing SaaS (PayBill C2B). See `.kilo/plans/1797152966180-nyumbaflow-report-market-improvements-plan.md` for roadmap.

## Run backend
Copy `.env.example` to `.env`, set secrets + Postgres. `pip install -r backend/requirements.txt && flask --app backend/app.py run` (dev) or `gunicorn --bind 0.0.0.0:5000 app:app` in `backend/` (prod, via Dockerfile). Migrations: `flask --app app.py db upgrade` before first run / after pull.
Managed Postgres: enable daily backups + periodically test restore (provider console). Health: `GET /api/health` (public), `GET /api/db-health` (auth or `X-Health-Secret`).

## M-Pesa PayBill loop
Account reference = unit number (printed on invoices/statements; keep stable per lease). Callbacks must be verified: set `DARAJA_CALLBACK_IP_ALLOWLIST` and/or `DARAJA_CALLBACK_SHARED_SECRET` (header `X-Daraja-Callback-Secret`); unverified callbacks are rejected (403, not inboxed) unless `MPESA_ALLOW_UNVERIFIED_CALLBACKS=true` (tests only). Exact-match verified payments auto-post once (dedupe on TransID); partial/over/unknown go to review queue (`GET /api/mpesa/transactions?status=review`, `POST .../allocate`, `POST .../reject`).

## Run frontend
`cd frontend && npm install && npm run dev` (proxies `/api` to 127.0.0.1:5000). Set `CORS_ORIGINS` on backend to the deployed frontend origin in production.

## Auth & messaging (Phase 1)
`POST /api/auth/login|register` return `refresh_token` (30d, rotating via `POST /api/auth/refresh`). `POST /api/auth/logout` revokes all tokens for the user (token_version). Password reset: `POST /api/auth/password-reset/request` (generic response, emailed link via SMTP_* env) + `POST /api/auth/password-reset/confirm`. Login/register/reset are rate-limited (429).
Tenant reminders: `POST /api/messaging/reminders/<tenant_id>` {template: rent_due|overdue|payment_received} and `POST /api/messaging/arrears-reminders` (all overdue tenants). WhatsApp-first when tenant.whatsapp_enabled, SMS fallback; MESSAGING_WEBHOOK_URL/API_KEY plug in any aggregator, unset = queued+logged (MessageLog). Docker: `docker compose up --build` (frontend :80 proxies /api to backend).

## Daraja go-live (M5)
Environments are gated by `MPESA_ENVIRONMENT` (unset = sandbox; invalid = startup/registration error). Sandbox: `MPESA_ENVIRONMENT=sandbox` + sandbox consumer key/secret + public HTTPS `MPESA_CALLBACK_BASE_URL`. Production (`api.safaricom.co.ke`) only after: Safaricom production app + PayBill approved, callback IPs allowlisted (`DARAJA_CALLBACK_IP_ALLOWLIST`, individual IPs), trusted proxy configured (`DARAJA_TRUSTED_PROXY_IPS` + pinned nginx IP in compose), TLS terminator in front of nginx.

Sandbox E2E round trip:
1. Start the stack with sandbox env; expose via public HTTPS (tunnel or deployed host).
2. Create PayBill configuration in the UI (sandbox shortcode from Daraja portal).
3. Register URLs: `python daraja_e2e.py <configuration_id>` (backend dir) or the UI button.
4. Simulate a C2B payment from the Daraja sandbox portal to that shortcode with account reference = unit number, amount = invoice total.
5. Verify in M-Pesa inbox: verified callback appears; exact match auto-posts (receipt created), otherwise review queue. Unverified/forged requests must 403.

Messaging outbox: messages sent while `MESSAGING_WEBHOOK_URL` is unset are stored `queued` with their body and flushed by the daily `message-outbox` scheduler job once a provider is configured. `queued` never means delivered.

## Privacy & compliance
See `docs/privacy.md` for the data-protection pack (roles, retention, DSAR
export via `GET /api/tenants/<id>/export`, breach runbook, processor
register). Status: operational draft — requires Kenyan counsel review
before public launch; do not treat it as a compliance claim.
