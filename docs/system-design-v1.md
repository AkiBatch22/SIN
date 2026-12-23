# ShopitNear V1 system design

**Status**  Local V1 demo design

This design covers the Dahiya Traders pilot at Suncity Heights. It builds on the [agreed V1 brief](../V1.md), the [build plan](superpowers/plans/2026-12-23-shopitnear-v1.md), and the decisions that [the store fulfils and collects payment](adr/0001-store-owns-fulfilment-and-payment-collection.md) and [a web order starts as a request](adr/0002-store-confirms-web-orders.md).

## Architecture review

| Principle | Current implementation |
| --- | --- |
| One deployable app with clear module ownership | FastAPI renders resident and counter pages. Access, catalogue, order, and delivery rules live in separate Python modules. PostgreSQL holds shared state. |
| The server owns business rules | Checkout rechecks prices, availability, and the window against PostgreSQL. The browser shows a review of that decision. |
| Safe retries and atomic changes | A household and submission identifier identify one order. Request creation, store confirmation, and run closure use database transactions. Confirmation locks the window and the order before assigning the order to a run. |
| Minimal counter work and private receipts | Staff confirm web requests, log manual orders with a shopping list, and close each run by flagging exceptions. Residents view web orders through their private receipt. The app uses the local database and serves its own browser assets. The store collects cash or UPI at handoff. |

## Workflow

1. **Reorder from the main shop page.** **Order again** returns to the invited resident’s catalogue at `/shop` with an empty basket. The resident starts a fresh selection using current catalogue prices and availability.
2. **Pick a delivery date and time at checkout.** Offer the store’s available windows in India time. Display the next available window as the default and allow the resident to choose another. Confirm the selected date, time range, fee, and total together. If the window becomes unavailable, keep the basket and ask the resident to select another before submitting.
3. **Keep one simple confirmation action.** For a request the store can fulfil as submitted, the counter still offers **Confirm order**. Under **Edit and confirm**, staff can change quantities, remove or substitute items, and select a different open delivery window.
4. **Get agreement before confirming a change.** Show staff the revised basket, fee, total, and window. Staff contact the resident through their existing phone or WhatsApp workflow and acknowledge the resident’s agreement in the counter form. ShopitNear records the staff member, timestamp, and approved change. If the resident is unreachable, the request stays unconfirmed and follows the existing cutoff rule.
5. **Update the same private receipt.** After confirmation, show the final basket, delivery window, total, and **Confirmed** status under the original receipt link. Refresh the receipt in the browser through missed drops and rescheduling until delivery or cancellation.
6. **Log manual orders directly into a run.** Capture the source, tower, flat, shopping list, and window. Name and mobile are optional. A logged order is already confirmed by the store and shares the run used for web orders in that window.
7. **Close the run by flagging missed drops.** Store the outcome of each drop and mark all unflagged orders delivered. Staff see unresolved drops above their queue and can reschedule or cancel each one. Rescheduling preserves the missed attempt.

## Routes and responsibilities

| Route | Behaviour |
| --- | --- |
| `POST /receipt/{token}/reorder` | Require the same household’s active invitation. Clear the basket and selected window, then redirect to `/shop`. A receipt grants access to its own order. |
| `GET /checkout` | Show upcoming open windows alongside a signed basket review covering the times displayed. The browser reflects the selected time immediately. |
| `POST /orders` | Validate the household, signed review, current offer, and submission key together. A stale price or unavailable window sends the resident back to review. |
| `GET /staff/orders/{id}/edit` | Show the current request and the store’s valid alternatives to authorized staff. |
| `POST /staff/orders/{id}/confirm` | Accept the order revision and, when edited, the final basket, chosen window, and approval acknowledgment. Revalidate and commit the changes and confirmation together. |
| `GET`, `POST /staff/orders/manual` | Load the form and save a confirmed Intercom or WhatsApp order and its run assignment together. |
| `POST /staff/runs/{id}/close` | Save each drop outcome and close the run in one transaction after the window starts. |
| `POST /staff/missed/{id}/resolve` | Reschedule to an open window or cancel the missed order. |
| `GET /receipt/{token}` | Render the current web order details and status. The page refreshes from the same origin and retains the resident’s language preference. |

FastAPI handlers translate forms to module operations. Catalogue owns product and price data. Orders owns the basket and its history. Delivery owns windows, cutoff, and run membership. Access owns staff and household scope.

## Data and transaction rules

- **DeliveryWindow** keeps explicit start and end timestamps and an intake-open flag. Store timestamps as timezone-aware values and display them in Asia/Kolkata. Selecting a different window changes this order’s assignment. Other households keep their existing windows.
- **Order and OrderLine** keep the current basket, totals in paise, state, and selected window. The first request records the quote the resident accepted. Unchanged lines retain their agreed prices during a staff edit. Show prices for replacements before staff confirm.
- **OrderAdjustment** records the original and revised lines, totals, and windows for a changed confirmation, plus the staff actor and timestamp. Use the same order ID and private receipt link. Existing orders without an adjustment retain their current receipt and state.
- **Order.source** distinguishes Web, Intercom, and WhatsApp. Manual sources store a free-text shopping list. A manual entry can create a counter-only household record for an address, separate from invitation issuance.
- **DeliveryRun and DeliveryAttempt** use the final window. Lock the relevant windows in a consistent order. The database permits one open attempt per order and one outcome per attempt. Closing the run writes delivered and missed outcomes atomically. Rescheduling creates a new attempt and keeps the historical miss in the closed run.
- A pending request can be edited and confirmed through its original cutoff. Moving it requires a target window that still accepts orders. A retry of the same confirmation keeps the same result and creates one delivery attempt. A competing edit or closed target prompts staff to review again.

## Scale and trade-offs

Keep the current pilot of one store and 10 to roughly 30 households. An indexed list of one store’s upcoming windows and one receipt lookup by order ID fit the existing FastAPI service and PostgreSQL database. A read-only refresh every five seconds for ten open receipts is about two requests per second. That gives residents a timely update while keeping the workflow on the existing local app and database.

Preset windows let residents choose a time the shop can actually serve. The store coordinates changed orders by phone or WhatsApp, which adds a human step only when the request changes. A single confirmation transaction keeps the receipt and delivery roster in sync.

Free-text entry keeps counter work short and gives up item-level catalogue reconciliation for manual orders. The local demo uses a one-click staff session on loopback with an explicit setting. Staff scope and CSRF checks still apply.

## Acceptance checks

- **Reorder** lands on the catalogue with all quantities at zero and preserves the original receipt.
- A resident can choose a different date and window. If the selected window closes or starts during checkout, the app preserves the basket and requires a new selection.
- Staff can confirm an unchanged request in one action. An edit requires recorded resident agreement before confirmation.
- Concurrent attempts to confirm or move a request produce one final basket and one active delivery attempt. The order appears only in the final window’s run.
- Open the original receipt in a separate resident session. It updates to **Confirmed** with the revised items, amount, and window while the browser remains on the same receipt.
- Log both manual sources into the same run as a confirmed web order. Close it with one or more missed drops, then verify follow-up and receipt updates from the original links.
