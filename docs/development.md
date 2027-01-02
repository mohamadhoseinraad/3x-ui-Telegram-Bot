# Application development

## Telegram flows

- `bot.dispatch_callback()` handles specific client-assignment callbacks ahead of the generic `callback_handler()` for both Telegram and the web panel. In that dispatcher, the `admin_server_` cases precede the broader `admin_` branch. Change keyboard payloads and their matching branches together. Keep callback data within Telegram's 64-byte limit and account for buttons already sent to users.
- Prompts use `context.user_data`. The shared `dispatch_text()` router gives active client assignments priority, then calls `handle_support_message()`, which also handles text receipts, wallet prompts, broadcasts, and admin input. Photo receipts enter through `handle_receipt()`. When adding a prompt, trace its success, retry, and cancel paths and clear the relevant state.
- `refresh_config_status()` and `show_extend_options()` currently extract the service email from the displayed Persian status line containing `📧 نام:`. Check these actions when editing status copy or formatting. For HTML and Markdown replies, escape user-provided text for the selected parse mode.
- Client assignment in `client_management.py` links an existing panel client to a local user. It stores the source `server_id` and sends the service links after the assignment succeeds. Keep the admin check on the handler and the local ownership check in `assign_config_to_user()`.

## Managing Telegram plans

1. Open `/admin` → **مدیریت پلن‌ها** and choose a paid plan (**پلن خرید**) or a gift (**پلن هدیه**).
2. Enter `name|GB|price|expiry` for a paid plan or `name|GB|expiry` for a gift. Price is in toman. Use `10d` for ten days, `30d` for thirty days, or a future Gregorian date in `YYYY-MM-DD` format for expiry at the end of that day in the bot process's local timezone.
3. Go to **مدیریت سرورها** → select a server → **پلن‌های این سرور**. Tap the plan to enable it on that server. Repeat for any other server where it should be available. Each new plan starts disabled on all servers, so a separate plan can be created for each server if the terms differ.

- A duration-based renewal adds days to the later of current expiry or the time of fulfillment. A fixed date sets the exact expiry for both a purchase and a renewal. Pending payments store the plan's expiration rule alongside quota, price, and server.
- Existing paid plans keep their previous server availability and use the database's global expiry date until edited. The two existing gift options start as one-day and seven-day plans, with per-server controls. A user can claim each gift once per server.
- On a manual server, gift claims go to the Telegram admin queue. The bot shows the admin the quota and target expiry to apply on that server. Rejection releases the gift reservation. A confirmed XUI rejection also allows an automatic gift retry. If XUI may have accepted the request without confirming it, the reservation is kept for reconciliation to avoid provisioning a second gift.

## Flask flows

- `app.py` uses `session["user_id"]` for ownership and `ADMIN_IDS` for admin access. Web accounts store password hashes in `web_accounts` and may have negative placeholder user IDs until linked. For identity changes, inspect bootstrap login, invite-code registration, and `link_web_account_to_telegram_id()`, which migrates associated records and can merge wallet balances.
- Use the existing login and admin decorators on protected routes. Ticket detail, reply, and close flows share the owner/admin checks in `database.py`. Validate ownership on the server when processing IDs or emails submitted by a form or callback.
- Flask uses the first active automated panel for new web orders and legacy configs without a server ID. Existing configs retain their server. Web extensions store structured targets and keep the legacy `EXT::` receipt format for compatibility.

## SQLite and payments

- `database.init_db()` creates tables and upgrades old files with `PRAGMA table_info` and conditional migrations. Verify schema changes with a fresh file, a representative legacy schema, and a second initialization. `db_utils.py` and `database.py` both expose a config deletion helper that removes related status logs. Check which helper the caller imports.
- `get_user_configs()` returns five-column tuples. `get_user_configs_with_server()` returns dictionaries with server metadata. `get_pending_payments()` returns positional tuples used by the bot and `templates/admin_pending.html`. Use `get_payment_record()` for a named row in approval logic.
- The Telegram catalog comes from `menus.build_vpn_plans()` with an explicit server ID and plan kind. It filters global status, per-server availability, and expired rules. Use the stable plan ID for Telegram buttons and retain `plan_key` in persisted payment records. The Flask menu uses the same server-specific catalog and handlers via `web_menu.py`.
- Keep price (`amount`, displayed in toman), quota (`plan_gb`), target email/client ID, and `server_id` distinct. Telegram queues direct receipts as `service`, `extension`, or `wallet_topup`. Text receipts use a `text:` prefix and photo receipts store a Telegram file ID. Older payment rows can lack quota, target, or server metadata. Compare the Telegram and Flask approval paths when changing the shared record.
- Automated wallet purchases and renewals call the panel during checkout. Manual-server wallet payments debit the wallet and queue an admin fulfillment step. Wallet top-ups require approval. Referral credit is guarded by `referral_bonus_paid` and tied to the first qualifying service purchase. For payment changes, exercise repeat actions and failures between panel calls, database updates, and notifications. The pending-status check and subsequent writes are separate operations in the current approval flows.

## Servers, quota, and expiry

- The `servers` table is the runtime source of server settings. `init_db()` seeds an empty table from `SERVERS_JSON` or the legacy single-server environment variables. Admin edits go to SQLite. `ALLOW_BUY` is the fallback until an administrator saves the shared sales setting in SQLite.
- Carry the chosen `server_id` through new orders and saved configs. For an existing config, resolve its server from the stored owner/config relationship. Older rows may have a null `server_id`. Treat any default-server fallback as explicit compatibility behavior.
- `xui_api.py` caches a `requests.Session` per server and retries once after HTTP 401 or 403. Configure the panel base URL including its custom path, without `/login` or `/panel/api`. Login checks `/csrf-token` independently of the client API. A read-only `/panel/api/clients/list` probe selects the email-based API when available. 2.x and early 3.x use inbound routes. Newer 3.x maps the panel's `uuid` to the local client ID. Quota and expiry belong to the shared client across inbounds. Deleting a shared client detaches only the configured inbound. Use the existing server-scoped API and preserve its return shapes. Mock the panel session or the helper at the calling module for local checks.
- Panel payloads store quotas in bytes and expiry as Unix milliseconds. Despite its parameter name, `create_client(..., total_gb, ...)` receives bytes. `extend_client(..., additional_gb, ...)` receives additional GB and converts the new total with `1024 ** 3`. SQLite stores config quotas in GB.
- `get_service_policy()` provides the quota cap and the fallback global expiry for legacy plans and payments. Cap values at or below zero permit any quota. `plan_expiry.py` resolves Telegram plan rules at fulfillment time. The XUI adapter uses the explicit expiry supplied by the caller.
- Manual servers are fulfilled by a Telegram admin message. The bot skips panel status requests for them. The notification service also skips manual servers and configs without server IDs. It runs once at bot startup, then hourly, and uses `last_notified` for a 24-hour cooldown. Successful local quota extensions clear that timestamp.

## Local verification

From the repository root with the Python environment activated, use a temporary working directory so the check starts without the project's local `.env`. This compiles Python and Jinja, runs initialization twice, and exercises basic Flask routes without starting a server or contacting Telegram or 3x-ui.

```sh
(
  repo_dir="$PWD"
  smoke_dir="$(mktemp -d)" || exit 1
  trap 'rm -rf "$smoke_dir"' EXIT
  cd "$smoke_dir" || exit 1
  PYTHONPATH="$repo_dir" PYTHONDONTWRITEBYTECODE=1 DB_FILE="$smoke_dir/smoke.db" \
    ADMIN_IDS=1001 BOT_TOKEN='' BOT_ID=test_bot SERVERS_JSON='' XUI_URL='' \
    python - <<'PY'
import os
from pathlib import Path

import app
import bot
from database import get_or_create_user, init_db

root = Path(os.environ["PYTHONPATH"])
for source in root.glob("*.py"):
    compile(source.read_bytes(), str(source), "exec")
for template in app.app.jinja_env.list_templates(extensions=("html",)):
    app.app.jinja_env.get_template(template)

init_db()
init_db()
assert callable(bot.main)
app.app.testing = True
client = app.app.test_client()
assert client.get("/login").status_code == 200
assert client.get("/dashboard").status_code == 302
get_or_create_user(1002, "test_user", "Test", None)
with client.session_transaction() as session:
    session["user_id"] = 1002
assert client.get("/dashboard").status_code == 200
assert client.get("/admin").status_code == 302
with client.session_transaction() as session:
    session["user_id"] = 1001
assert client.get("/admin").status_code == 200
PY
)
```

Add targeted checks for the flow being changed. For Telegram handlers, use synthetic updates and mock outbound methods on the context bot. For Flask forms, use `app.test_client()` and a temporary database. For multi-server changes, include two server IDs and an existing config on the second server so a mistaken default can be detected.

Run the Telegram plan regression tests from the project root with `BOT_TOKEN='' SERVERS_JSON='' XUI_URL='' ADMIN_IDS=1 python -m unittest discover -s tests`.

## Atlas Pay in Telegram

Set `ATLASPAY_API_KEY` in the deployment's private `.env` and recreate the bot
with an image containing the updated requirements. An empty key hides the new
payment option and stops status checks. Keep the key configured while orders
are outstanding. The bot contacts `https://api.atlaspay.space/api/v1` directly
over HTTPS by default. Set `ATLASPAY_USE_PROXY=true` to use `TELEGRAM_PROXY_URL`
for checkout, polling and verification independently of `XUI_USE_PROXY`. The bot
requires a configured proxy in that mode and never retries directly. No incoming webhook or new public port is needed.

- On a purchase or extension, select **پرداخت با اطلس‌پی**. For top-ups choose
  **کیف پول → شارژ با اطلس‌پی**. The default accepted range is 50,000 to
  2,000,000 whole toman. Ask Atlas Pay support to enable **نمایش مستقیم اطلاعات پرداخت**
  to show the order's full destination card, holder and bank in the private checkout
  message. Without a full card, customers must open the payment page. The receipt
  bot link works independently of the Mini App. Atlas Pay cards are independent
  of `TELEGRAM_DIRECT_PAY` and are never saved in the local payment record. The customer
  should transfer the exact gateway total. Only the base amount counts toward
  the wallet or referral calculation.
- The SQLite initialization adds `atlas_orders` and links it to the existing
  payment snapshot. The bot checks active invoices about every 25 seconds,
  then less frequently after the deadline. It stops polling orders still marked
  expired after seven hours past the deadline. The owner's **بررسی پرداخت**
  button can still verify late payments after that.
- Unverified payments stay out of the admin approval queue. Verified payments
  on manual servers enter the existing manual fulfillment queue. Wallet credits
  are committed atomically. For automatic servers, a single verifier claims
  the order before making an external panel request.
- An admin alert for `atlas_review` requires manual reconciliation. Compare the
  provider order ID, received amount and the local payment ID with the panel's
  actual client and quota before taking action. A partial payment or interrupted
  panel write never triggers automatic redelivery. The bot does not issue refunds.

### Telegram admin routing

Open `/admin` → **تنظیمات اطلس‌پی** to enable or disable new Atlas Pay
checkouts and switch the gateway between direct and proxy access. **تست اتصال اطلس‌پی**
checks the account endpoint without creating a transaction or displaying account data. Disabling
new checkouts keeps verification running for outstanding invoices while the
key is configured. Under **مدیریت سرورها**, select an automatic server to
change its panel route or test a fresh login. Testing does not activate a server.

Overrides persist in SQLite. **بازگشت به تنظیمات محیط** restores the route from
`ATLASPAY_USE_PROXY` or the server's `XUI_USE_PROXY` and `XUI_PROXY_SERVER_IDS`
defaults. A proxy route requires `TELEGRAM_PROXY_URL` in each affected process.
The server's activation status is independent of its route.
