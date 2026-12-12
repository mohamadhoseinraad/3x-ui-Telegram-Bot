import hashlib
import hmac
import json
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import urlencode

import bot
import database as db
from mini_app import create_app


TOKEN = "12345:synthetic-token"


def signed_data(user_id, age=0):
    fields = {
        "auth_date": str(int(time.time()) - age),
        "query_id": "test-query",
        "user": json.dumps({"id": user_id, "first_name": "<Test>"}),
    }
    check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
    secret = hmac.digest(b"WebAppData", TOKEN.encode(), hashlib.sha256)
    fields["hash"] = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
    return urlencode(fields)


class MiniAppTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp_dir = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "DB_FILE", Path(temp_dir) / "mini.sqlite"))
        self.enterContext(patch("config.ENV_SERVERS", []))
        self.enterContext(patch("config.BOT_TOKEN", TOKEN))
        self.enterContext(patch("config.BOT_ID", "test_vpn_bot"))
        self.enterContext(patch("config.ALLOW_BUY", True))

        self.app = create_app()
        self.app.testing = True
        self.client = self.app.test_client()
        db.get_or_create_user(42, "first", "First", None)
        db.get_or_create_user(43, "second", "Second", None)
        db.adjust_wallet_balance(42, 1234)
        db.save_server("alpha", "Alpha", "https://panel-alpha.invalid", "synthetic", "", 1,
                       server_type="manual")
        db.save_server("beta", "Beta", "https://panel-beta.invalid", "synthetic", "", 2,
                       host="vpn-beta.invalid", sub_port=443)
        self.beta_ref = db.get_server("beta")["server_ref"]
        key = db.save_vpn_plan("Beta plan", 2, 15, expiry_rule="10d")
        self.plan_id = db.get_vpn_plan(key)["plan_id"]
        db.set_server_plan_active("beta", self.plan_id, True)
        self.service_id = db.save_new_config(42, "first@vpn", "synthetic-first", 2, server_id="beta")
        self.other_id = db.save_new_config(43, "second@vpn", "synthetic-second", 5, server_id="alpha")

    def test_dashboard_requires_fresh_signed_data(self):
        dashboard = "/mini-app/dashboard?lang=en"
        valid = signed_data(42)
        for raw in ("", "user=%", signed_data(42, age=3601), signed_data(42, age=-300),
                    signed_data(True), valid.replace("test-query", "modified"), valid + "&user=forged"):
            with self.subTest(raw=raw):
                response = self.client.post(dashboard, json={"init_data": raw})
                self.assertEqual(response.status_code, 401)

        self.assertIn(b'lang="fa" dir="rtl"', self.client.get("/mini-app").data)
        response = self.client.post(dashboard, json={"init_data": valid, "user_id": 43})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn(b"1,234", response.data)
        self.assertIn(b"first@vpn", response.data)
        self.assertNotIn(b"second@vpn", response.data)
        self.assertIn(f"mini_offer_{self.beta_ref}_{self.plan_id}".encode(), response.data)
        self.assertNotIn(b"synthetic-first", response.data)

    def test_service_details_use_owner_and_assigned_server(self):
        status = {"is_active": True, "remaining_gb": 1.5, "total_gb": 2, "expiry_time_ms": 0, "subId": "sub"}
        with patch("mini_app.get_client_status", return_value=status) as fetch_status:
            response = self.client.post(
                f"/mini-app/services/{self.other_id}", json={"init_data": signed_data(42)}
            )
            self.assertEqual(response.status_code, 404)
            fetch_status.assert_not_called()

            response = self.client.post(
                f"/mini-app/services/{self.service_id}", json={"init_data": signed_data(42)}
            )
            self.assertEqual(response.status_code, 200)
            fetch_status.assert_called_once_with("beta", "first@vpn")
            self.assertIn(b"vless://synthetic-first@vpn-beta.invalid", response.data)
            self.assertIn(b"https://vpn-beta.invalid:443/sub/sub", response.data)

            response = self.client.post(
                f"/mini-app/services/{self.other_id}?lang=en", json={"init_data": signed_data(43)}
            )
            self.assertIn(b"Usage is managed manually", response.data)
            self.assertEqual(fetch_status.call_count, 1)

    async def test_chat_handoff_requires_confirmation_and_preserves_server(self):
        chat = SimpleNamespace(type="private")
        user = SimpleNamespace(id=42, username="first", first_name="First", last_name=None)
        message = SimpleNamespace(chat=chat, chat_id=42, message_id=10, reply_text=AsyncMock())
        update = SimpleNamespace(effective_user=user, effective_chat=chat, message=message)
        action = f"mini_offer_{self.beta_ref}_{self.plan_id}"
        context = SimpleNamespace(args=[action], user_data={"selected_server_id": "alpha"})

        await bot.start_command(update, context)
        keyboard = message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(keyboard[0][0].callback_data, action)
        self.assertNotIn("pending_order", context.user_data)

        query = SimpleNamespace(
            data=action, from_user=user, message=message, answer=AsyncMock(), edit_message_text=AsyncMock()
        )
        await bot.callback_handler(SimpleNamespace(callback_query=query), context)
        order = context.user_data["pending_order"]
        self.assertEqual(order["server_id"], "beta")
        self.assertEqual(order["amount"], 15)

        query.message = SimpleNamespace(chat_id=42, message_id=9)
        with patch.object(bot, "_fulfill_order_with_wallet", new_callable=AsyncMock) as fulfill:
            await bot.handle_payment_method_choice(query, "pay_wallet", user.id, context)
            fulfill.assert_not_awaited()
        self.assertIs(context.user_data["pending_order"], order)

    async def test_bot_configures_commands_and_mini_app_menu(self):
        telegram = SimpleNamespace(set_my_commands=AsyncMock(), set_chat_menu_button=AsyncMock())
        url = "https://vpn.example.com/mini-app"
        with patch.object(bot, "MINI_APP_URL", url):
            await bot.configure_bot(SimpleNamespace(bot=telegram))
        telegram.set_my_commands.assert_awaited_once()
        menu_button = telegram.set_chat_menu_button.await_args.kwargs["menu_button"]
        self.assertEqual(menu_button.web_app.url, url)
