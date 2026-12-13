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
