import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import bot
import database as db
from menus import build_vpn_plans
from plan_expiry import DAY_MS, parse_plan_expiry, plan_expiry_ms


class TelegramPlanTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.db_path = Path(temp_dir.name) / "plans.sqlite"
        self.enterContext(patch.object(db, "DB_FILE", self.db_path))
        self.enterContext(patch.object(bot, "ADMIN_IDS", [1]))
        self.enterContext(patch("config.ALLOW_BUY", True))
        self.enterContext(patch("config.TELEGRAM_DIRECT_PAY", True))
        self.enterContext(patch("config.ENV_SERVERS", []))
        self.user = SimpleNamespace(id=42, username="tester", full_name="Test User")
        self.query = SimpleNamespace(
            from_user=self.user,
            message=SimpleNamespace(chat_id=42, message_id=5),
            edit_message_text=AsyncMock(),
            answer=AsyncMock(),
        )
        self.context = SimpleNamespace(
            user_data={"selected_server_id": "alpha"},
            bot=SimpleNamespace(send_message=AsyncMock()),
        )

    def init_catalog(self):
        db.init_db()
        db.save_server("alpha", "Alpha", "https://alpha.invalid", "test", "", 1)
        db.save_server("beta", "Beta", "https://beta.invalid", "test", "", 1)
        db.get_or_create_user(42, "tester", "Test", None)

    def add_plan(self, kind="paid", expiry_rule="10d"):
        key = db.save_vpn_plan("Test plan", 2, 0 if kind == "gift" else 15, kind=kind, expiry_rule=expiry_rule)
        return db.get_vpn_plan(key)

    def catalog(self, server_id, kind="paid"):
        return build_vpn_plans(db.get_service_policy(), server_id=server_id, kind=kind)

    def test_existing_catalog_upgrades_without_losing_availability(self):
        with sqlite3.connect(self.db_path) as conn:
            conn.execute(
                "CREATE TABLE vpn_plans (plan_id INTEGER PRIMARY KEY AUTOINCREMENT, plan_key TEXT UNIQUE, name TEXT, gb REAL)"
            )
            conn.execute("INSERT INTO vpn_plans (plan_key, name, gb) VALUES ('old', 'Old plan', 4)")
        self.init_catalog()
        db.init_db()
        self.assertIn("old", self.catalog("alpha"))
        self.assertEqual(len(self.catalog("alpha", "gift")), 2)

    async def test_admin_creates_and_enables_plan_on_one_server(self):
        self.init_catalog()
        self.query.from_user = SimpleNamespace(id=1)
        await bot.handle_admin_plan_callback(self.query, "admin_plan_add_paid", self.context)
        update = SimpleNamespace(
            effective_user=self.query.from_user,
            message=SimpleNamespace(text="Ten days|2|15|10d", reply_text=AsyncMock()),
        )
        await bot.handle_support_message(update, self.context)
        plan = db.get_vpn_plan("ten_days")
        self.assertEqual(plan["expiry_rule"], "10d")
        self.assertNotIn("ten_days", self.catalog("alpha"))
        self.assertNotIn("ten_days", self.catalog("beta"))

        await bot.handle_admin_server_callback(self.query, "admin_server_plans_alpha", 1, self.context)
        server = db.get_server("alpha")
        callback = f"admin_server_offer_{server['server_ref']}_{plan['plan_id']}"
        await bot.handle_admin_server_callback(self.query, callback + "_1", 1, self.context)
        self.assertIn("ten_days", self.catalog("alpha"))
        self.assertNotIn("ten_days", self.catalog("beta"))
        await bot.handle_admin_server_callback(self.query, callback + "_0", 1, self.context)
        self.assertNotIn("ten_days", self.catalog("alpha"))

    async def test_gift_claim_is_per_server_and_per_plan(self):
        self.init_catalog()
        first = self.add_plan("gift")
        second = self.add_plan("gift")
        db.set_server_plan_active("alpha", first["plan_id"], True)
        db.set_server_plan_active("alpha", second["plan_id"], True)
        db.set_server_plan_active("beta", first["plan_id"], True)
        alpha_ref = db.get_server("alpha")["server_ref"]
        beta_ref = db.get_server("beta")["server_ref"]
        first_alpha = f"gift_{alpha_ref}_{first['plan_id']}"
        with patch.object(bot, "create_client", side_effect=[("a", None), ("b", None), ("c", None)]) as create:
            await bot.handle_free_trial(self.query, first_alpha, 42, self.context)
            await bot.handle_free_trial(self.query, first_alpha, 42, self.context)
            self.assertEqual(create.call_count, 1)
            await bot.handle_free_trial(self.query, f"gift_{alpha_ref}_{second['plan_id']}", 42, self.context)
            self.context.user_data["selected_server_id"] = "beta"
            await bot.handle_free_trial(self.query, first_alpha, 42, self.context)
            self.assertEqual(create.call_count, 2)
            await bot.handle_free_trial(self.query, f"gift_{beta_ref}_{first['plan_id']}", 42, self.context)
            self.assertEqual(create.call_count, 3)
        self.assertEqual(len(db.get_user_configs_with_server(42)), 3)

    async def test_gift_retry_distinguishes_rejection_from_uncertain_creation(self):
        self.init_catalog()
        plan = self.add_plan("gift")
        db.set_server_plan_active("alpha", plan["plan_id"], True)
        ref = db.get_server("alpha")["server_ref"]
        callback = f"gift_{ref}_{plan['plan_id']}"
        with patch.object(
            bot, "create_client", side_effect=[(None, "rejected"), bot.ClientCreationUncertain("timeout")]
        ) as create, patch.object(bot.logger, "exception"):
            await bot.handle_free_trial(self.query, callback, 42, self.context)
            await bot.handle_free_trial(self.query, callback, 42, self.context)
            await bot.handle_free_trial(self.query, callback, 42, self.context)
        self.assertEqual(create.call_count, 2)

    async def test_direct_payment_requires_active_card_and_cancel_stops_receipts(self):
        self.init_catalog()
        plan = self.add_plan()
        db.set_server_plan_active("alpha", plan["plan_id"], True)
        ref = db.get_server("alpha")["server_ref"]
        await bot.handle_plan_selection(self.query, f"offer_{ref}_{plan['plan_id']}", 42, self.context)

        def buttons():
            markup = self.query.edit_message_text.call_args.kwargs["reply_markup"]
            return [button.callback_data for row in markup.inline_keyboard for button in row]

        async def click(data):
            self.query.data = data
            await bot.callback_handler(SimpleNamespace(callback_query=self.query), self.context)

        self.assertNotIn("pay_direct", buttons())
        await click("pay_wallet")
        self.assertNotIn("pay_direct", buttons())
        self.assertNotIn("wallet_topup", buttons())
        db.add_payment_card("test", "test")
        await click("pay_wallet")
        self.assertIn("pay_direct", buttons())
        card_id = db.get_active_payment_cards()[0]["card_id"]
        with patch("config.TELEGRAM_DIRECT_PAY", False):
            await click("pay_direct")
            self.assertNotIn("pay_direct", buttons())
            self.assertNotIn("awaiting_direct_receipt", self.context.user_data)
            await click("wallet_topup")
            self.assertNotIn("wallet_topup", buttons())
            self.assertNotIn("awaiting_wallet_topup_amount", self.context.user_data)

        await bot.handle_plan_selection(self.query, f"offer_{ref}_{plan['plan_id']}", 42, self.context)
        self.assertIn("pay_direct", buttons())
        db.toggle_payment_card(card_id)
        await click("pay_direct")
        self.assertNotIn("pay_direct", buttons())
        self.assertNotIn("awaiting_direct_receipt", self.context.user_data)

        db.toggle_payment_card(card_id)
        await click("pay_direct")
        self.assertIn("cancel_payment", buttons())
        self.query.message.message_id = 4
        await click("cancel_payment")
        self.assertTrue(self.context.user_data["awaiting_direct_receipt"])
        self.query.message.message_id = 5
        await click("cancel_payment")
        self.assertNotIn("pending_order", self.context.user_data)
        self.assertNotIn("awaiting_direct_receipt", self.context.user_data)
        update = SimpleNamespace(effective_user=self.user, message=SimpleNamespace(
            text="hello", photo=[SimpleNamespace(file_id="test")], reply_text=AsyncMock()))
        with patch.object(bot, "process_receipt_submission") as submit:
            await bot.handle_support_message(update, self.context)
            await bot.handle_receipt(update, self.context)
            submit.assert_not_called()

    async def test_card_topup_deactivation_and_cancel(self):
        self.init_catalog()
        db.add_payment_card("test", "test")
        card_id = db.get_active_payment_cards()[0]["card_id"]
        reply = AsyncMock(return_value=SimpleNamespace(chat_id=42, message_id=6))
        update = SimpleNamespace(effective_user=self.user, message=SimpleNamespace(text="100", reply_text=reply))
        await bot.prompt_wallet_topup_amount(self.query, self.context)
        db.toggle_payment_card(card_id)
        await bot.handle_support_message(update, self.context)
        self.assertNotIn("awaiting_wallet_topup_receipt", self.context.user_data)

        db.toggle_payment_card(card_id)
        await bot.prompt_wallet_topup_amount(self.query, self.context)
        await bot.handle_support_message(update, self.context)
        self.assertTrue(self.context.user_data["awaiting_wallet_topup_receipt"])
        self.query.data = reply.call_args.kwargs["reply_markup"].inline_keyboard[0][0].callback_data
        self.query.message.message_id = 6
        await bot.callback_handler(SimpleNamespace(callback_query=self.query), self.context)
        self.assertNotIn("awaiting_wallet_topup_receipt", self.context.user_data)
        self.assertNotIn("wallet_topup_amount", self.context.user_data)

    async def test_payment_approval_uses_the_order_snapshot(self):
        self.init_catalog()
        plan = self.add_plan()
        db.set_server_plan_active("alpha", plan["plan_id"], True)
        ref = db.get_server("alpha")["server_ref"]
        await bot.handle_plan_selection(self.query, f"offer_{ref}_{plan['plan_id']}", 42, self.context)
        self.context.user_data["awaiting_direct_receipt"] = True
        update = SimpleNamespace(effective_user=self.user, message=SimpleNamespace(reply_text=AsyncMock()))
        await bot.process_receipt_submission(update, self.context, text_data="test receipt")
        payment_id = db.get_pending_payments()[0][0]
        self.assertEqual(db.get_payment_record(payment_id)["expiry_rule"], "10d")
        db.update_vpn_plan(plan["plan_id"], "Changed plan", 4, 25, "30d")
        db.set_server_plan_active("alpha", plan["plan_id"], False)
        with patch("time.time", return_value=2_000_000_000), patch.object(
            bot, "create_client", return_value=("new-client", None)
        ) as create:
            await bot.approve_payment(self.query, payment_id, self.context)
        self.assertEqual(create.call_args.args[2:], (2 * 1024**3, 2_000_000_000_000 + 10 * DAY_MS))
        self.assertEqual(db.get_payment_record(payment_id)["status"], "approved")

    async def test_wallet_renewal_uses_the_configs_server_and_current_expiry(self):
        self.init_catalog()
        plan = self.add_plan()
        db.set_server_plan_active("beta", plan["plan_id"], True)
        db.save_new_config(42, "service@vpn", "client", 3, server_id="beta")
        db.adjust_wallet_balance(42, 30)
        self.query.message.text = "📧 نام: service@vpn"
        await bot.show_extend_options(self.query, self.context)
        await bot.handle_extend_selection(self.query, f"renew_{plan['plan_id']}", 42, self.context)
        self.assertEqual(self.context.user_data["pending_order"]["server_id"], "beta")

        current_expiry = 2_000_000_000_000 + 5 * DAY_MS
        with patch("time.time", return_value=2_000_000_000), patch.object(
            bot, "get_client_status", return_value={"expiry_time_ms": current_expiry, "total_gb": 3, "subId": "sub"}
        ), patch.object(bot, "extend_client", return_value=(True, None)) as extend:
            await bot.handle_payment_method_choice(self.query, "pay_wallet", 42, self.context)
        extend.assert_called_once_with("beta", "service@vpn", "client", 2, current_expiry + 10 * DAY_MS)
        self.assertEqual(db.get_wallet_balance(42), 15)

    async def test_manual_gift_rejection_releases_reservation_and_approval_keeps_it(self):
        self.init_catalog()
        db.save_server("alpha", "Alpha", "", "", "", 1, server_type="manual")
        plan = self.add_plan("gift")
        db.set_server_plan_active("alpha", plan["plan_id"], True)
        ref = db.get_server("alpha")["server_ref"]
        callback = f"gift_{ref}_{plan['plan_id']}"
        with patch.object(bot, "create_client", Mock(side_effect=AssertionError("unexpected panel call"))):
            await bot.handle_free_trial(self.query, callback, 42, self.context)
            first_id = db.get_pending_payments()[0][0]
            await bot.reject_payment(self.query, first_id, self.context)
            await bot.handle_free_trial(self.query, callback, 42, self.context)
            second_id = db.get_pending_payments()[0][0]
            await bot.approve_payment(self.query, second_id, self.context)
            expiry_ms = self.context.user_data["awaiting_manual_config"]["expiry_ms"]
            update = SimpleNamespace(
                effective_user=SimpleNamespace(id=1),
                message=SimpleNamespace(text="test service link", reply_text=AsyncMock()),
            )
            await bot.handle_support_message(update, self.context)
            await bot.handle_free_trial(self.query, callback, 42, self.context)
        self.assertFalse(db.get_pending_payments())
        self.assertEqual(db.get_payment_record(second_id)["status"], "approved")
        config, = db.get_user_configs_with_server(42)
        self.assertEqual(db.get_manual_config_expiry(config["email"], 42, "alpha"), expiry_ms)

    def test_expiry_duration_and_fixed_date(self):
        now = 2_000_000_000_000
        future_expiry = now + DAY_MS
        self.assertEqual(parse_plan_expiry("30"), "30d")
        self.assertEqual(plan_expiry_ms("30d", {}, now_ms=now), now + 30 * DAY_MS)
        self.assertEqual(
            plan_expiry_ms("10d", {}, now_ms=now, current_expiry_ms=future_expiry),
            future_expiry + 10 * DAY_MS,
        )
        self.assertEqual(
            plan_expiry_ms("10d", {}, now_ms=now, current_expiry_ms=now - DAY_MS),
            now + 10 * DAY_MS,
        )
        self.assertEqual(
            plan_expiry_ms("2040-01-01", {}, now_ms=now),
            plan_expiry_ms("2040-01-01", {}, now_ms=now, current_expiry_ms=future_expiry),
        )
        with self.assertRaises(ValueError):
            plan_expiry_ms("2020-01-01", {}, now_ms=now)


if __name__ == "__main__":
    unittest.main()
