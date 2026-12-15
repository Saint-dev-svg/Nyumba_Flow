# NyumbaFlow Privacy & Data-Protection Pack (M8 Stage 8)

> **Status:** operational draft for launch — **not legal advice and not a
> claim of compliance.** Kenyan counsel must review against the Data
> Protection Act, 2019 (DPA) and ODPC guidance before public launch.

## 1. Roles
- **Data controller:** the landlord/property manager using NyumbaFlow for
  their tenants' data.
- **NyumbaFlow (operator):** processor hosting the platform on behalf of
  landlords; determines means only for account security and billing.
- **Sub-processors:** hosting provider, messaging aggregator (when
  configured), Safaricom Daraja (payments), email/SMTP provider.

## 2. Data we hold
Account data (landlord/manager name, email, hashed password), tenant
records (name, email, phone, national-ID last-4), lease/invoice/payment
records, maintenance requests, message history (incl. rendered bodies),
and security/audit logs. We do **not** store tenant passwords (portal
access is by expiring magic link) or full national ID numbers.

## 3. Purposes & lawful basis (summary for counsel to confirm)
Rent billing and collection, arrears communication, receipts/statements,
security and fraud prevention, and subscription billing. Marketing
communications are out of scope for the pilot.

## 4. Retention schedule (operational defaults — confirm with counsel)
| Data | Retention |
|---|---|
| Tenant records + leases/invoices/payments | Life of tenancy + 7 years (tax limitation aligned; confirm) |
| Message logs | 2 years after send, then delete body, keep metadata 7 years |
| Audit logs | 7 years |
| Expired portal/reset tokens | Deleted/skipped by expiry; rows purged ≤30 days after expiry |
| Backups | Daily dumps, 7-day rolling retention (off-host copy required) |
| Dormant landlord accounts | Review annually; delete/anonymise after notice |

Deletion procedure (manual until automated): identify records by
landlord/tenant ID, export any DSAR bundle first, then delete in FK order
(messages → allocations → receipts → payments → charges → invoices →
leases → tenant) or anonymise PII fields where financial records must be
retained by law; record the deletion in the runbook log with date/operator.
**Never delete via raw SQL without a preceding backup.**

## 5. Data-subject rights procedure
1. **Access:** landlord (controller) exports the bundle via
   `GET /api/tenants/<tenant_id>/export` (landlord-scoped) and provides it
   to the tenant; verify requester identity through the landlord.
2. **Correction:** landlord corrects via tenant edit endpoints.
3. **Deletion/objection:** follow §4; explain legal-retention exceptions.
4. **Opt-out of reminders:** `messaging_opt_out` flag (tenant PATCH) stops
   SMS/WhatsApp reminders immediately; transactional receipts unaffected.
Respond within the DPA timeline (counsel to confirm — plan for ≤30 days).

## 6. Breach response runbook
1. Contain: revoke sessions (token_version bump / manager deactivation),
   rotate exposed secrets (JWT, Daraja shared secret, DB password),
   disable affected PayBill configurations if callback integrity is in doubt.
2. Assess: what data, whose, when; preserve logs (they are structured and
   secret-redacted).
3. Notify: counsel-led assessment against ODPC/data-subject notification
   duties and timelines under the DPA; prepare regulator/subject notices.
4. Recover: restore from the latest verified backup if data integrity is
   lost (see README backup section); communicate status to affected landlords.
5. Review: post-incident note appended to this file (date, scope, actions).

## 7. ODPC registration
Determine with counsel whether NyumbaFlow/the operator must register as a
data controller/processor with the Office of the Data Protection
Commissionerabove aplicable thresholds for the pilot's data volume and
categories; record the determination and any registration number here.
Do not represent registration status publicly until confirmed.

## 8. Processor register (maintain going forward)
| Processor | Purpose | Data involved | Status |
|---|---|---|---|
| Hosting/compute provider | Runs app + Postgres | All platform data | TO SELECT (M8 deployment) |
| Safaricom Daraja | Rent + subscription payments | Payment references, amounts, phone refs | Sandbox only until go-live |
| Messaging aggregator | SMS/WhatsApp delivery | Phone numbers, message bodies | Not yet configured |
| Email/SMTP provider | Receipts, resets, dunning | Email addresses, message bodies | Not yet configured |

## 9. Security measures in place (summary)
Encryption in transit via the deployment TLS terminator (M8 Stage 3),
hashed passwords, refresh-token revocation, role/owner-scoped
authorization on every endpoint, rate-limited auth endpoints, callback
source verification, audit logging of money actions, secret-redacting
logs, and config fail-fast at boot. Residual risks and launch gates are
tracked in `.kilo/plans/1797152966180-m8-deployment-hardening-plan.md`.
