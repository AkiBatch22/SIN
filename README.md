# ShopitNear V1

The local Dahiya Traders storefront, counter, and private web receipt. An invited resident can search the catalogue, place an order, and reorder from an empty basket. The shopkeeper confirms web orders, logs intercom and WhatsApp orders, and manages delivery runs from one queue.

## Run locally on Windows

From the project directory, use PowerShell 7 with uv and PostgreSQL installed. The database helper defaults to PostgreSQL 18 and accepts a different installation through the -Bin parameter. It uses a separate cluster in .local/postgres on port 55432 and generates local credentials in .env.

~~~powershell
uv sync --python 3.13
./scripts/local-db.ps1
& ./.venv/Scripts/alembic.exe upgrade head
& ./.venv/Scripts/shopitnear-seed.exe --window-minutes 5
& ./.venv/Scripts/python.exe -m uvicorn shopitnear.main:create_app --factory --host 127.0.0.1 --port 8765 --no-access-log --no-proxy-headers
~~~

Open [the counter sign-in](http://127.0.0.1:8765/staff/sign-in) and click **Open demo counter**. For an existing `.env`, add `SHOPITNEAR_LOCAL_DEMO=true` to enable this on localhost. Open the resident invitation at `/invite/<SHOPITNEAR_DEMO_INVITE>` in a separate browser profile. Use dummy contact details, such as 9999999999. The receipt stays in the browser and the phone number stays in PostgreSQL.

## Try the resident checkout

1. Open the household invitation. Search for milk, then search for a product the store does not carry to see the no-results message.
2. Set Toned milk to two cartons, then select **Review basket**. Check the delivery window, fee, and total before requesting the order. Use **हिन्दी** to switch the storefront, checkout, and receipt to Hindi.
3. In checkout, choose a delivery date and time. The review updates as soon as you select it. Click **Request order** when ready.
4. Enter a name and the dummy number 1, then submit. The error summary links to the mobile field and the basket stays in place. Use 9999999999 to submit the demo order.
5. On the counter, choose **Edit and confirm** to change quantities, substitute an item, or select a different delivery window. Review the total with the resident, record their agreement, and choose **Confirm updated order**. The open resident receipt reflects the changes.
6. Select **Order again** on the private receipt to return to the main shop with an empty basket.

## Try the counter and delivery run

1. In the queue, click **Log manual order**. Pick **Intercom** or **WhatsApp**, enter the tower, flat, and shopping list, and choose a delivery window. Click **Log confirmed order** to add the drop to the same run as confirmed web orders for that window.
2. Once that window starts, reload the queue, tick **Mark missed** beside any failed drop, and click **Close delivery run**. The other drops become **Delivered**. Any affected web receipt updates in the browser.
3. Under **Missed deliveries**, pick an open window and click **Reschedule**, or click **Cancel missed order**. A fresh invocation of the seed command creates another window when there are no upcoming ones.

Stop the app with Ctrl+C in its terminal. Stop only the dedicated ShopitNear database with `./scripts/local-db.ps1 -Action stop`.

## Verify

~~~powershell
& ./.venv/Scripts/ruff.exe check src migrations tests
& ./.venv/Scripts/alembic.exe check
& ./.venv/Scripts/pytest.exe -q
~~~

The integration and browser tests create isolated temporary databases on the local PostgreSQL instance. The browser test uses installed Chrome on Windows. Set SHOPITNEAR_BROWSER_CHANNEL to choose a different installed Chromium channel, or install Playwright Chromium on other platforms. Set SHOPITNEAR_EVIDENCE_DIR to save walkthrough screenshots.

The one-click counter is for the localhost demo with sample data. Disable demo mode for a deployment with real orders. Runtime connections are limited to the browser and PostgreSQL.

## Host a founder demo on Vercel

Import the repository as a FastAPI project. Connect a fresh PostgreSQL database in the Vercel Marketplace. The hosted app accepts `DATABASE_URL` from the integration or an explicit `SHOPITNEAR_DATABASE_URL`. Set `SHOPITNEAR_SESSION_SECRET`, `SHOPITNEAR_DEMO_INVITE`, and `SHOPITNEAR_DEMO_PASSWORD` to separate random secrets. Leave Vercel's system environment variables enabled so the app recognizes its deployment domains.

Before sharing the demo, run `alembic upgrade head` and `shopitnear-seed --window-minutes 15` with those variables pointed at the dedicated hosted database. Run the seed command again to replenish expired demo windows. The hosted counter uses the `counter` username and the seeded password. Give the founder the hosted `/invite/<SHOPITNEAR_DEMO_INVITE>` URL to open the resident view and `/staff/sign-in` to open the staff view. The hosted database starts with sample data from the seed command.
