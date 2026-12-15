# NyumbaFlow Premium UI Re-skin — Implementation Plan

**Approved direction:** Full premium re-skin, same layouts/workflows · deep-navy sidebar + bright content · custom SVG/CSS charts + gradients + motion (no photos, no new chart/icon libraries) · staged rollout per milestone discipline (tested + committed/pushed per stage, screenshotted desktop + mobile). Baseline: `main` @ `b6487d1` (post Operations restyle), tokens in `frontend/src/index.css` (navy `--color-navy:#14213d` exists but sidebar is still white, `App.css:341-352`), Inter loaded, ui primitives in `frontend/src/components/ui.jsx`.

## Design language (what "premium" means here)
- **Shell:** deep-navy sidebar (`#14213d` → subtle vertical gradient to `#0e1a30`), white logo lockup, grouped nav with emerald active pill + left indicator bar, soft inner scroll, user card at bottom. Top header gains a fine bottom border + backdrop blur only if free (no new deps).
- **Surfaces:** white cards, hairline borders, restrained layered shadows (panel shadow token), generous spacing (space scale), 10–14px radii, gradient accent only on primary CTAs/KPI highlights (emerald `#2e6b4f`→`#3d9970` family, navy for headings).
- **Type:** Inter throughout; larger tighter page titles, tabular numerals for money (`font-variant-numeric: tabular-nums`), eyebrow labels in emerald/navy.
- **Data viz (custom SVG, no library):** KPI sparkline strips, 12-month collection bars (from financial report — may need a small series endpoint or reuse snapshots; prefer existing endpoints, no API change unless trivial aggregation), occupancy donut, arrears aging bars. All `role="img"` + aria-labels, reduced-motion safe.
- **Motion:** 120–200ms ease transitions on hover/active/focus, card lift on hover (translateY −1px + shadow), respect `prefers-reduced-motion` (already global rule).
- **Status:** pill system extended with dot+label, consistent everywhere; destructive = danger tokens.

## Stages (each: implement → lint/test/build → screenshot desktop+375px → commit/push SAINT)

### P1 — Tokens & shell (navy sidebar)
- `index.css`: gradient tokens (`--gradient-navy`, `--gradient-accent`), shadow scale, tabular-nums utility class.
- `App.css`: `.app-sidebar` navy gradient, nav-item light-on-dark states (hover white/10, active emerald pill), brand lockup white, sidebar user card, mobile drawer navy + backdrop.
- `App.jsx` shell only (DashboardShell/header): no structure/handler changes except class hooks if needed.
- **Acceptance:** sidebar reads premium at 1440/375px; active page obvious; contrast of nav text ≥4.5:1 on navy; keyboard focus visible on dark.

### P2 — Dashboard & charts
- `App.jsx` PropertyOverview + KPI strip → premium KPI cards with sparkline/donut (data already fetched: arrears, financial, occupancy), gradient primary card (Overdue or Collected), quick actions as accent buttons, property cards with hover lift + subtle left accent. Empty state gets a styled CTA card (no illustration assets).
- New `frontend/src/components/charts.jsx`: `Sparkline`, `Donut`, `BarRow` (pure SVG/CSS, tested).
- **Acceptance:** charts render correct values vs API payloads (component tests with fixtures); no layout shift on KPI load failure (cards hide, list intact).

### P3 — Core pages (Properties/Units, Tenants, Leases)
- Apply premium card/form/table treatments from Stage B primitives: gradient section headings rule, elevated form panels, pill statuses, hover-lift list cards, grouped selects retained. Detail grids get soft surface-warm background cells.
- **Files:** `App.jsx` sections + `App.css`. **Preserve:** all handlers/validation/focus behaviors from Stages D.

### P4 — Financial & payment pages
- Financial Overview: gradient KPI emphasis, collection-rate table polish (right-aligned numerals via tabular-nums), occupancy donut reuse, CSV button in accent style.
- Invoices/Payments/Mpesa inbox: lifecycle pills with dots, allocation remaining-total emphasis, receipt print unchanged (print CSS excluded from re-skin), Mpesa cards with amount-forward heading.
- Monthly Billing: meter rows as mini-cards, generation summary as success panel.

### P5 — Operations, Subscription, Tenant Portal, Auth
- Operations cards get premium headers/icon dots (inline SVG only); Subscription: gradient plan card, verified/manual badges (already distinct), banner treatments; Tenant Portal: navy header band, card sections, amount hierarchy; Login/Register/Reset: navy gradient welcome panel (replace flat panel), elevated form card, error summary styling. **Preserve** portal token persistence (Stage G) and print styles.

### P6 — Mobile, a11y & final polish
- Breakpoint pass (320/375/768/1024/1440): sidebar becomes bottom-bar or drawer consistently (keep current drawer), tables scroll or card-collapse, forms single-column, touch targets ≥44px primary actions.
- A11y sweep: focus-visible on dark sidebar, contrast re-check (muted text ≥4.5:1), `prefers-reduced-motion`, aria labels on charts, heading/focus order after navigation (Stage B behavior preserved).
- **Acceptance:** no horizontal page overflow at 320px (scrollable table regions excepted + keyboard-focusable), keyboard-only completion of login→invoice→payment path, screenshots archived in PR/commit notes.

## Guardrails
- No backend/API changes (charts consume existing endpoints; if a series is unavailable, P2 falls back to KPI-only viz — no new endpoint in this milestone).
- No new npm dependencies (hand-rolled SVG charts + inline SVG icons only).
- Print stylesheets untouched; tenant portal token flow untouched.
- Every stage: `npm run lint && npm test && npm run build`, backend untouched (spot-check `pytest backend/test_milestone8.py` not required — no backend diff), `git diff --check`, commit as SAINT, push `main`.
- Visual QA screenshots at desktop + 375px attached per stage before committing (browser/preview or local screenshots described in commit body).

## Deferred (explicitly)
Property photos/upload, illustration artwork, dark mode, router/TypeScript migration, skeleton-loading library, icon library.
