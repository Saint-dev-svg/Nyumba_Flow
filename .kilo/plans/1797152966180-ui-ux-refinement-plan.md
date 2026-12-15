# NyumbaFlow UI/UX Refinement — Minimalist Professional (staged plan)

**Direction:** white/light-grey surfaces, deep navy primary, muted emerald accents, restrained borders/shadows, consistent spacing/type. **Constraints:** no `App.jsx` rewrite, no new dependencies (icons: inline SVG only), no backend/API changes except where a workflow defect requires it, staged commits per stage with tests.

## Audit findings (summary)
- **Architecture:** `App.jsx` 4,161-line monolith (state-based nav, no router/deep-links, refresh resets to Overview), `App.css` 4,162 lines, satellites: `MonthlyBillingPage` (360), `BillingSettingsPage` (180), `OperationsPage` (120), `SubscriptionPage` (68), `TenantPortal` (66), `AuthForms` (M6). No UI/icon libraries; Inter named but never loaded; Vite-purple favicon still default.
- **Tokens:** only 11 color/radius/shadow tokens (`index.css:1-24`), no navy anywhere, no spacing/type/breakpoint tokens; ~60 ad-hoc hexes, 7 secondary-text greys, 9 border greys, ~12 near-whites, duplicated recipes (4× success surface, 5× card-hover, 3× select blocks, 4× detail grids). 13 button classes, no shared base, no danger variant; heights 34–48px adrift.
- **Pages:** core landlord flow (Overview→Properties→Tenants→Leases→Monthly Billing→Invoices→Payments→Reports) is built with good loading/error patterns; **Operations/Subscription/TenantPortal have effectively no design system** (inline styles/native controls). Defects: reset form shows both steps at once; subscription claim always targets `openInvoices[0]`; Mpesa assign uses `window.prompt` for a raw lease ID; arrears button lives inside metric grid; Other-Invoices eyebrow mislabeled "Utility billing"; charge category select has one option; portal refresh loses token (router check fails → login); Operations actions lack confirmations.

## Stage A — Design tokens & global styling
- **Files:** `frontend/src/index.css`, `frontend/index.html`, `frontend/public/favicon.svg`, `frontend/src/App.css` (token sweep only).
- **Work:** redefine tokens — page `#f8fafc`-class light grey, surface white, text deep navy `#14213D` family (contrast-checked), accent muted emerald (keep `#456b55` role, rename values), add `--color-border-strong`, `--color-success/warning/info` (+bg/border), `--color-navy-*` scale; spacing scale (4/8/12/16/24/32), type scale tokens, breakpoint tokens documented (CSS vars can't be used in media queries — keep a documented literal set 420/620/760/900/1120 and consolidate duplicates); **load Inter via Google Fonts `<link>` in `index.html`** (approved; system sans remains offline fallback), `theme-color` meta, replace favicon with navy "N" mark. Replace ad-hoc hex clusters with tokens (batch by cluster: borders, near-whites, muted text).
- **Preserve:** all class names/layouts; print stylesheets untouched.
- **Tests/acceptance:** lint/build; visual spot-check login + dashboard; contrast spot-checks (text ≥4.5:1, large ≥3:1) documented.

## Stage B — Shared components & navigation shell
- **Files:** new `frontend/src/components/ui.jsx` (Button variants incl. danger, Card, Field, Alert, StatusPill, EmptyState, LoadingState), `App.jsx` shell sections only, `App.css`.
- **Work:** rebuild buttons on one base (heights 48/36, one hover/disabled/focus model, danger variant for Void/Reject); unify alerts into `Alert` (error/success/warning/info); `Field` component with label+error association (`aria-invalid`/`aria-describedby`, generalizing the tenant-email pattern); `StatusPill` variants incl. invoice lifecycle trios tokenized; skip-link, focus-to-heading on navigate (`tabIndex=-1`), single nav landmark, remove duplicate h1/h2 (header shows page title, pages drop duplicate h2 or header yields); mobile sidebar: inert/trap + ≥44px targets; replace `window.confirm/alert/prompt` (18 sites) with in-page dialogs inline per site (confirmations for destructive/financial actions; lease assignment becomes a small inline form with lease select from `/api/leases`).
- **Preserve:** nav items/order, all handlers/endpoints.
- **Tests:** component tests for Button/Alert/Field; lint/build; keyboard walkthrough login→nav→logout.

## Stage C — Dashboard (Overview + shell home)
- **Files:** `App.jsx` `PropertyOverview` section, `App.css`.
- **Work:** KPI cards (total outstanding, overdue count/amount, occupancy, collected this month — from existing `/api/reports/*` endpoints, no new APIs), quick actions (Record payment, Monthly Billing, Create invoice), clickable property cards, empty-state CTA to Properties. Keep existing loading/error/partial-failure pattern.
- **Acceptance:** first screen answers "what needs attention today" without navigation.

## Stage D — Core property-management pages
- **Files:** `App.jsx` Properties/Units, Tenants(+Statement), Leases sections; `App.css`.
- **Work:** remove nested-card borders (spacing/dividers only); fix "Add unit" form placement (directly under heading, focus moves to it) and orphan grid cell; portal-invite replaces `window.prompt` with inline result panel + copy button; statement scrolls into view on open; phone number wraps instead of hiding ≤760px; lease form selects grouped by property (optgroup), overlap warning associated to date fields (`aria-describedby`), cannot-activate reason reachable by keyboard; shorten card-button accessible names (restructure to heading+link pattern where feasible without breaking handlers); unify date formatting (localized helper everywhere).

## Stage E — Financial & payment pages
- **Files:** `App.jsx` Invoices/Payments/Receipt/Allocations, `MonthlyBillingPage.jsx`, Mpesa inbox, Financial Overview, Arrears.
- **Work:** fix Other-Invoices eyebrow; remove fake single-option charge category select (render static label); deactivate Remove when utilities single-charge; create-invoice CTA stays; allocation form gets live remaining-total + per-charge max hints + field-linked errors (no raw charge IDs — map to charge labels); receipt toolbar wraps on mobile, Email receipt gets busy state; Mpesa inbox: amount in heading, detail panel scrolls/focuses on open (`aria-controls`+id), metadata in labeled scrollable region, assign-via-select (with Stage B dialogs), filtered-empty reset; Financial: fix filter grid wrap (button row), month input required-guard, metric `<small>` styling, category labels humanized, occupancy failure shown as inline note not silent disappearance, zero-activity summary; Arrears: reminder button out of metric grid into actions row, tenant/invoice rows link to detail views, money columns right-aligned.

## Stage F — Operations & subscription pages (bring inside design system)
- **Files:** `OperationsPage.jsx`, `SubscriptionPage.jsx`, `TenantPortal.jsx` (Stage G shared shell), `App.css` (new page-specific sections).
- **Work:** real cards/forms/tables with `.field-group`s; per-section error+retry; loading skeletons/spinners consistent with app pattern; confirmations for deposit Apply/Refund; busy states per-action (not global freeze); lease picker shows tenant+property+unit context (no raw IDs); Subscription: per-invoice claim selector (fix `openInvoices[0]`), claim/reconcile in real forms (Enter submits), failure keeps entered reference, no assertive `role=alert` banners on mount (use status text), invoices as table/list with payment-code column weight.

## Stage G — Tenant portal
- **Files:** `TenantPortal.jsx`, `App.jsx` router check, `App.css`.
- **Work:** bring portal into design system (navy/emerald tokens, cards, `formatKes`-consistent amounts via local formatter import from `lib/money.js`); fix refresh trap (persist token to `sessionStorage` on first load *before* stripping the URL, and have the router check accept the stored token — staff pattern already used for landlord tokens; clear it on 401/expiry); per-section loading with `Promise.allSettled` (one failed endpoint doesn't blank the portal) + retry; invoice rows as compact cards; maintenance form with success confirmation; copy buttons for PayBill shortcode/reference.

## Stage H — Responsive, accessibility & final polish
- **Files:** `App.css` (breakpoint consolidation: 420/620/760/900/1120 documented set; fix 761–1240px content-width gaps for financial filters + utilities charge controls), all pages.
- **Work:** tables: sticky first column or card fallback ≤760px, keyboard-scrollable regions (`tabIndex=0`, labeled); detail grids collapse to 1 column at ≤440px; receipt toolbar wraps; ≥44px targets for text/dismiss/remove buttons; focus-visible strength (tokenized, contrast-safe); `prefers-reduced-motion` guard; contrast pass on muted small text (≥4.5:1); remove dead classes (`lease-status`, `arrears-table`, `unit-fields`, `.signed-in-state`, `--color-surface-warm`), Vite assets; print styles preserved.
- **Acceptance:** 320/375/768/1024/1440px passes with no horizontal page overflow (table containers excepted and keyboard-scrollable); keyboard-only walkthrough login→invoice→payment completes; axe-style manual checks recorded.

## Testing per stage
Lint + existing Vitest suites green after every stage; new component tests in B (ui), F (Operations/Subscription smoke + claim selector), G (portal allSettled/refresh persistence); visual acceptance = screenshot pass at desktop + 375px per touched page (manual checklist in PR description). Commit+push per stage as SAINT, stopping for review between stages if requested.

## Approved decisions
- **Typeface:** Inter via Google Fonts `<link>` (system sans fallback) — Stage A.
- **Tenant portal token:** persist to `sessionStorage` before stripping URL; reload-safe (Stage G).

## Deferred (explicitly)
Router/TypeScript migration of remaining `App.jsx` pages, loading skeleton library, dark mode, icon library (inline SVG only, no new deps).
