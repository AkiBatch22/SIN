# ShopitNear V1 Implementation Plan

**Goal**  Prove that one invited household can place and repeat an order with Dahiya Traders and that staff can deliver orders with less counter and delivery work.

**Architecture**  One FastAPI deployment serves the storefront and the counter. PostgreSQL stores the catalogue, access grants, orders, delivery windows, runs, and delivery attempts. Each module owns its business rules and writes.

**Tech stack**  Python 3.13, uv, FastAPI, Jinja2, HTMX, SQLAlchemy 2, psycopg 3, Alembic, PostgreSQL, managed OIDC for staff, pytest, Playwright, and GitHub Actions.

**Spec**  [Agreed V1 brief](../../../V1.md) and [founder-build QA findings](../../../qa-live/QA-report.md).

## Proposed repository structure

```text
ShopitNear/
├── pyproject.toml, uv.lock, README.md, .env.example
├── src/shopitnear/
│   ├── main.py, config.py, db.py
│   ├── access/       # Staff identity, household invites, private receipts
│   ├── catalogue/    # Products, prices, availability, search
│   ├── orders/       # Basket, order entry, confirmation, status
│   ├── delivery/     # Windows, runs, delivery attempts
│   ├── web/          # HTTP routes, Jinja templates, HTMX, locale and CSS
│   └── setup/        # Repeatable local/staging seed and pilot provisioning
├── migrations/       # Alembic revisions
├── tests/{unit,integration,e2e}/
├── .github/workflows/ci.yml
└── docs/
```

## Constraints and review focus

- The pilot covers Dahiya Traders, Suncity Heights, and 10 invited households growing toward 30. Staff own picking, packing, delivery, and collecting cash or UPI at handoff.
- The two screens share a catalogue. English and Hindi include correct document language and readable messages at mobile and tablet widths.
- Store intake can close early. Existing confirmed orders keep their window. Unconfirmed requests expire at the window start. Test exact boundaries with a controlled clock and transaction races using PostgreSQL.
- The household and store come from server-side access checks. Test resident, staff, and receipt access with separate seeded identities and scopes.
- Test double-request behavior after a dropped response, an outdated cart, a missed handoff, and a stale counter connection. Seed fake contacts and test flats in staging.

## Build sequence and gates

### 1. Foundation and seed

- [ ] Configure the app factory, settings, database session, migrations, health checks, and pytest fixtures. Add an idempotent seed for one store, a tower and flat, three products, one open window, and staff membership. Use a test-only identity fixture in automated tests.
- [ ] Prove that a fresh Postgres database migrates to head, running the seed twice preserves one copy of each record, and readiness reports database failure clearly. Run the unit and integration suites on a standard Linux CI runner.

### 2. First end-to-end order

- [ ] Implement one household invitation, a small catalogue and guest checkout, an authenticated counter queue with confirmation, an initial tower run, and a private receipt. Use the full order lifecycle for this slice, including one close action for a successful run.
- [ ] Add a Playwright journey at phone width that opens the invitation, orders one item, confirms and closes the run from a second browser context, then verifies Delivered on the original receipt. Add integration tests for rejected staff access, one-order receipt scope, and a double submission creating one order.

### 3. Complete the resident experience

- [ ] Add search, empty and unavailable catalogue states, delivery-window selection and fee before submission, stale-quote review, server-side contact validation, and Order again. Return the resident to the catalogue with an empty basket.
- [ ] Test a price or stock change between checkout and submission, a window selected before intake closed, invalid contact details, no search matches, and an empty basket after reopening the shop from a receipt. Test English and Hindi document language and keyboard access to form errors.

### 4. Complete the counter workflow

- [ ] Add quick free-text entry for intercom and WhatsApp, approved substitutions, manual intake closure, the exact window cutoff, and missed handoff resolution. Close a run against its known roster. Keep the missed attempt and make a fresh attempt if staff arrange a new window.
- [ ] Test two staff actions racing to confirm an order, confirmation at the cutoff, and intake closure competing with a new checkout. Close a three-order run with one missed drop, retry the close, and verify exactly two delivered orders and one open follow-up. Reschedule the missed order and verify the original attempt remains visible.

### 5. Run a staging rehearsal

- [ ] Provision managed sign-in, production-shaped settings, and synthetic staging fixtures. Finish the bilingual counter, five-second refresh while the queue is open, one alert per new request, and a stale/reconnecting message. Add health and error monitoring and document a database restore and intercom fallback.
- [ ] Run the full Playwright flow on mobile and tablet sizes. Rehearse on the actual counter device with two simultaneous guest orders, a lost connection, and an audible alert. Verify migrations, access boundaries, and a restore into a separate database before using real data.

### 6. Start the measured pilot

- [ ] Record a baseline week before the four-week trial. Invite the first 10 existing households only after a staff member independently completes the staging flow. Grow toward 30 once the queue and delivery runs are manageable during a rush.
- [ ] Use distinct households with a second web order without a reminder for the repeat-order measure. Compare active staff time per delivered order in comparable baseline and pilot periods. The pilot targets are at least half of invited households reordering and at least a 20% reduction in staff time per delivery.

## Cost decision

- **Build and local tests:** Use the existing development machine and local PostgreSQL. CI can run within the free plan allowance or run locally. [GitHub Actions billing](https://docs.github.com/en/billing/concepts/product-billing/github-actions)
- **Hosted preview:** A free Render web service, Neon Free PostgreSQL, and a free managed sign-in tier such as Auth0 can cover a small synthetic-data preview within plan limits. Render suspends idle free services after 15 minutes, and Neon applies compute and storage limits. [Render free tier](https://render.com/docs/free) · [Neon plans](https://neon.com/docs/introduction/plans) · [Auth0 pricing](https://auth0.com/pricing)
- **Live pilot:** Budget for an always-on app and dependable database backups if the free preview misses the counter or restore gates. Render Free Postgres expires after 30 days, leaving little buffer around baseline, staging, and a four-week pilot. [Render free-tier limits](https://render.com/docs/free)
