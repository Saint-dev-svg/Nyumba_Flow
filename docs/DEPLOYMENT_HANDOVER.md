# NyumbaFlow — Deployment Handover

_Development paused awaiting hosting funding. The application is
code-complete and automated-test-verified; it has **not** been deployed
or externally verified. Do not confuse the two._

## Current status
- Branch `main`, HEAD `9352fd4` (local == origin, clean tree) at handover.
- Migration head: `d4e5f6a7b8c9` (16 revisions, single linear chain).
- **Automated tests:** backend 401 passed; frontend 27 passed, lint + build clean.
- **Local verification:** app run locally (Windows dev setup + cloud sandbox);
  backup/restore drill executed once against a sandbox Postgres.
- **Production verification:** none. No live Daraja, messaging, SMTP, TLS,
  or production-host behaviour has ever been exercised.

## Completed development milestones (implemented + tested, not deployed)
M1 correctness/isolation · M2 core workflows + tenant portal · M3 scheduler
loop (+M3.1 reminder corrections) · M4 reporting (+M4.1 dual-basis cash/accrual) ·
M5 Daraja production gating + message outbox (+follow-up) · M6 frontend completion ·
M7 verified subscription payments, lifecycle, dunning · M8 deployment hardening
(Stages 1–8) · UI Refinement Stages A–H · Premium re-skin P1–P6.

## Deployment architecture (as defined in repo)
Compose services on private network `appnet` (subnet `172.28.10.0/24`):
`db` postgres:16 (named volume `pgdata`, healthchecked) → `backend`
(gunicorn×2, runs `flask db upgrade` on boot, non-root, healthchecked) →
`frontend` nginx (only published port `${FRONTEND_PORT:-80}:80`, static IP
172.28.10.10, proxies `/api/` to backend, healthchecked). `redis` backs rate
limiting (healthchecked). `scheduler` (same backend image,
`python -m scheduler_main`, starts after backend healthy, **no healthcheck** —
supervision is via restart policy + ScheduledJobRun history). No other
service publishes a port. TLS is **not** terminated in-repo: an external
terminator must sit in front of frontend:80, which is also the single
trusted proxy for Daraja callback IP verification.

## Required infrastructure (external — none provisioned yet)
1. VPS/cloud host with Docker + Compose; verify subnet 172.28.10.0/24 is free
   on that host (see Resume step 2).
2. Domain name + DNS pointing at the host.
3. TLS terminator (cloud LB or host proxy) on 443 in front of frontend:80.
4. Firewall: default-deny; allow SSH (key-only) and 80/443 **only once TLS
   is ready** — Compose publishes frontend on all interfaces by default.
5. Off-host backup storage (S3-compatible) — scripts only write locally.
6. Safaricom Daraja portal account: sandbox app now; production app + PayBill
   approval for launch. Platform PayBill shortcode for subscriptions.
7. Messaging aggregator (SMS/WhatsApp) and SMTP credentials.
8. Kenyan counsel review of `docs/privacy.md` (DPA/ODPC) before real tenants.

## Resume deployment — in order
1. `git pull origin main` (verify HEAD 9352fd4 or later).
2. Provision host. Firewall first: default-deny, SSH key-only, nothing else
   open yet. Check the subnet: `docker network ls`, then for each network
   `docker network inspect <name>` and compare every IPAM subnet — none may
   overlap 172.28.10.0/24.
3. Domain DNS → host. TLS terminator configured and verified (443 → frontend:80).
   Only now open 80/443 in the firewall. Do not start the frontend service
   publicly before this step.
4. Create `.env` from `.env.example` + code references with REAL secrets.
   Note: `SUBSCRIPTION_PRICE_PER_UNIT_KES`, `REDIS_URL`,
   `PLATFORM_PAYBILL_SHORTCODE`, `LOG_LEVEL` are consumed by the code but
   missing from `.env.example` — add them. Boot refuses placeholder
   `change-me` secrets and invalid Daraja/pricing config.
5. `docker compose up -d --build`; confirm all services healthy
   (`docker compose ps`); `docker network inspect appnet` shows frontend at
   172.28.10.10; register a landlord; smoke-test login and one full flow.
6. Backups: schedule `./scripts/backup.sh` daily on the host (cron/systemd —
   not implemented for you), copy dumps off-host same day. Run one timed
   restore drill: `CONFIRM_RESTORE=yes ./scripts/restore.sh <dump> drill_db`
   (drops/recreates the target DB — drill DB only), then verify row counts.
7. Daraja sandbox round trip per README "Daraja go-live" (register URLs via
   `backend/daraja_e2e.py <configuration_id>`, simulate payment, verify inbox).
8. Configure live messaging/SMTP; run `message-outbox` (scheduler does daily);
   confirm backlog drains. Counsel sign-off on privacy pack. Pilot go/no-go.

## Environment variables (names only — see .env.example + code)
DB_USER/DB_PASSWORD/DB_HOST/DB_PORT/DB_NAME · JWT_SECRET_KEY · FLASK_DEBUG ·
PORT · CORS_ORIGINS · MPESA_ENVIRONMENT (=sandbox until go-live) ·
MPESA_CONSUMER_KEY/MPESA_CONSUMER_SECRET/MPESA_CALLBACK_BASE_URL ·
DARAJA_CALLBACK_IP_ALLOWLIST/DARAJA_CALLBACK_SHARED_SECRET/
DARAJA_TRUSTED_PROXY_IPS (individual IPs, not CIDR) ·
MPESA_ALLOW_UNVERIFIED_CALLBACKS (tests only; boot refuses it in prod) ·
PLATFORM_PAYBILL_SHORTCODE · SUBSCRIPTION_PRICE_PER_UNIT_KES · REDIS_URL ·
HEALTH_CHECK_SECRET · LOG_LEVEL · MESSAGING_WEBHOOK_URL/MESSAGING_API_KEY ·
SMTP_HOST/PORT/FROM/USER/PASSWORD · APP_BASE_URL · FRONTEND_PORT ·
BACKUP_DIR/RETENTION_DAYS (scripts only)

## Known limitations & outstanding risks
- Zero live external verification: Daraja (sandbox round trip never run with
  real portal credentials), messaging, SMTP, TLS, production host.
- Scheduler container has never run on a real host; first-boot ordering
  (backend migrates → scheduler starts) should be observed once.
- Backups: local dumps only until off-host copy + cron are set up by you;
  restore drill proven on sandbox DB, not on target hardware. RPO ≤24h if
  daily schedule is kept; RTO unmeasured.
- At-least-once message delivery (provider-accept-then-DB-rollback can
  re-send); refunds/reversals not modelled for rent or subscriptions.
- Privacy pack is a draft pending Kenyan counsel; retention is manual.

## Implemented vs externally verified
- Implemented + automated tests: all M1–M8, UI refinement, premium re-skin.
- Locally verified: Windows dev runs, cloud sandbox runs, one sandbox
  backup/restore drill, gunicorn smoke test.
- Not externally verified: any Safaricom, messaging, SMTP, TLS, or
  production-host behaviour. Treat first deployment as a supervised pilot.
