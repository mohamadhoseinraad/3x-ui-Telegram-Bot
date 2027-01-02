import asyncio
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import atlaspay
import bot
import config
import database as db
import menus


class AtlasTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "DB_FILE", Path(directory) / "test.sqlite"))
        self.enterContext(patch.object(config, "ENV_SERVERS", []))
        self.enterContext(patch.object(config, "ATLASPAY_API_KEY", "synthetic"))
        self.enterContext(patch.object(bot, "ADMIN_IDS", [1]))
        self.api = self.enterContext(patch.object(atlaspay, "request"))
        self.context = SimpleNamespace(user_data={}, bot=SimpleNamespace(send_message=AsyncMock()))
        db.init_db()
        db.get_or_create_user(42, "tester", "Tester", None)
        db.save_server("first", "First", "https://first.invalid", "test", "", 1)
        db.save_server("second", "Second", "https://second.invalid", "test", "", 2)
        self.paid = dict(success=True, paid=True, id=51, merchantOrderRef="ref", status="settled",
                         totalAmountToman=101234, requiresManualDelivery=False)
        self.api.return_value = self.paid

    def save(self, kind="wallet_topup"):
        order = bot._build_order(kind, "Test", 2, 100000, "back", email="test@vpn", client_id="cid",
                                 plan_key="test", server_id="second", expiry_rule="10d")
        return db.save_atlas_order(42, order, "ref", 51, 101234, int(time.time()) - 100)

    async def test_wallet_checkout(self):
        self.api.return_value = dict(orderId=51, trackingCode="abc", totalAmountToman=101234,
                                     paymentDeadlineAt="2099-01-01T00:00:00.000Z",
                                     customerStartLink="https://t.me/test/pay?startapp=test",
                                     receiptBotLink="https://t.me/test?start=test")
        user = SimpleNamespace(id=42)
        query = SimpleNamespace(from_user=user, data="atlas_topup", answer=AsyncMock(), edit_message_text=AsyncMock())
        await bot.callback_handler(SimpleNamespace(callback_query=query), self.context)
        message = SimpleNamespace(text="۱۰۰٬۰۰۰", chat_id=42, reply_text=AsyncMock())
        await bot.handle_support_message(SimpleNamespace(effective_user=user, message=message), self.context)
        payload = self.api.await_args.kwargs["json"]
        self.assertEqual(payload["baseAmountToman"], 100000)
        self.assertEqual(payload["customerTelegramId"], 42)
        self.assertEqual(db.get_atlas_order(1)["merchant_ref"], payload["merchantOrderRef"])
        self.assertFalse(db.get_pending_payments())
        text = message.reply_text.await_args.args[0]
        self.assertIn("101,234", text)
        self.assertIn("100,000", text)
        self.assertIn("1,234 تومان", text)
        self.assertIn("03:30:00", text)
        self.assertIn("برای دیدن شماره کارت", text)
        self.assertIn(self.api.return_value["receiptBotLink"], text.splitlines())
        self.assertEqual(message.reply_text.await_args.kwargs["parse_mode"], "HTML")
        buttons = message.reply_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertEqual(buttons[0][0].url, self.api.return_value["customerStartLink"])
        self.assertIn(buttons[0][0].url, message.reply_text.await_args.args[0].splitlines())
        self.assertTrue(message.reply_text.await_args.kwargs["disable_web_page_preview"])
        self.assertEqual(buttons[2][0].callback_data, "atlas_check_1")
        self.assertEqual(len(buttons), 3)
        self.assertFalse(self.context.user_data)

    async def test_atlas_card_details_belong_only_to_checkout_message(self):
        number = "0" * 16
        self.api.return_value = dict(
            orderId=55, trackingCode="abc", totalAmountToman=560830,
            paymentDeadlineAt="2099-01-01T22:00:00Z",
            customerStartLink="https://t.me/test/pay?startapp=test",
            receiptBotLink="https://t.me/test?start=test",
            cardNumber=number, cardHolderName="A & B", bankName="<Bank>",
        )
        order = bot._build_order("service", "Test <plan>", 2, 500000, "back", server_id="second")
        with patch.object(config, "TELEGRAM_DIRECT_PAY", False):
            text, keyboard = await atlaspay.checkout(42, order)
        self.assertIn(f"<code>{number}</code>", text)
        for value in ("A &amp; B", "&lt;Bank&gt;", "Test &lt;plan&gt;", "560,830", "60,830",
                      "2099-01-02", "<code>abc</code>"):
            self.assertIn(value, text)
        self.assertNotIn("برای دیدن شماره کارت", text)
        self.assertNotIn("شارژ کیف پول", text)
        self.assertEqual(keyboard.inline_keyboard[1][0].url, self.api.return_value["receiptBotLink"])
        self.assertNotIn(number, str(dict(db.get_atlas_order(1))))
        self.assertNotIn(number, str(dict(db.get_payment_record(1))))

    def test_masked_or_invalid_card_is_never_a_destination(self):
        for number in (None, "0000********0000", "123", "0" * 17):
            self.assertEqual(atlaspay.destination_lines(dict(
                cardNumberMasked="0000********0000", cardNumber=number, cardHolderName="Unknown")), [])

    def test_menu_and_amount_limits(self):
        def offered(value):
            return any(b.callback_data == "pay_atlas" for r in menus.get_payment_method_keyboard(amount=value).inline_keyboard for b in r)
        for amount in (50000, 2000000):
            self.assertTrue(offered(amount))
        for amount in (49999, 50000.5, 2000001):
            self.assertFalse(offered(amount))
        with patch.object(config, "ATLASPAY_API_KEY", ""):
            self.assertFalse(offered(100000))
            self.assertEqual(len(menus.get_wallet_keyboard().inline_keyboard), 1)

    async def test_owner_only_and_idempotent_after_restart(self):
        pid = self.save()
        await bot.check_atlas_payment(pid, self.context, 43)
        self.api.assert_not_awaited()
        db.init_db()
        async def verify(*args, **kwargs):
            await asyncio.sleep(0)
            return self.paid
        self.api.side_effect = verify
        await asyncio.gather(bot.check_atlas_payment(pid, self.context, 42),
                             bot.poll_atlas_payments(self.context))
        await bot.check_atlas_payment(pid, self.context, 42)
        self.assertEqual(db.get_wallet_balance(42), 100000)
        self.assertEqual(db.get_payment_record(pid)["status"], "approved")

    async def test_manual_delivery_never_credits_or_queues_receipt(self):
        pid = self.save()
        self.api.return_value = dict(self.paid, requiresManualDelivery=True, actualReceivedAmountToman=70000)
        await bot.check_atlas_payment(pid, self.context, 42)
        self.assertEqual(db.get_wallet_balance(42), 0)
        self.assertEqual(db.get_atlas_order(pid)["status"], "atlas_review")
        self.assertFalse(db.get_pending_payments())
        self.assertEqual(self.context.bot.send_message.await_args_list[0].kwargs["chat_id"], 1)

    async def test_invalid_confirmation_and_transient_errors(self):
        pid = self.save()
        for change in (dict(id=12), dict(merchantOrderRef="wrong"), dict(totalAmountToman=1),
                       dict(paid=False), dict(status="admin_review")):
            self.api.return_value = dict(self.paid, **change)
            await bot.check_atlas_payment(pid, self.context, 42)
        self.api.side_effect = TimeoutError
        await bot.check_atlas_payment(pid, self.context, 42)
        self.assertEqual(db.get_wallet_balance(42), 0)
        self.assertEqual(db.get_atlas_order(pid)["status"], "atlas_waiting")

    async def test_expired_then_paid_purchase(self):
        pid = self.save("service")
        self.api.side_effect = [dict(self.paid, status="expired", paid=False), self.paid, self.paid]
        await bot.poll_atlas_payments(self.context)
        self.assertEqual(db.get_atlas_order(pid)["status"], "atlas_waiting")
        db.defer_atlas_order(pid, 0)
        with patch.object(bot, "create_client", return_value=("new", None)) as create:
            await bot.poll_atlas_payments(self.context)
            await bot.check_atlas_payment(pid, self.context, 42)
        create.assert_called_once()
        self.assertEqual(create.call_args.args[0], "second")
        self.assertEqual(create.call_args.args[2], 2 * 1024**3)
        self.assertEqual(db.get_config_by_client_id("new")["server_id"], "second")
        self.assertEqual(db.get_atlas_order(pid)["status"], "approved")

    async def test_renewal_preserves_server_and_expiry(self):
        db.save_new_config(42, "test@vpn", "cid", 1, "second")
        pid = self.save("extension")
        status = dict(total_gb=1, expiry_time_ms=2100000000000)
        with patch.object(bot, "get_client_status", return_value=status), patch.object(
                bot, "extend_client", return_value=(True, None)) as renew:
            await bot.check_atlas_payment(pid, self.context, 42)
            await bot.check_atlas_payment(pid, self.context, 42)
        renew.assert_called_once_with("second", "test@vpn", "cid", 2, 2100864000000)
        self.assertEqual(db.get_atlas_order(pid)["status"], "approved")

    async def test_panel_timeout_never_replays_creation(self):
        pid = self.save("service")
        with patch.object(bot, "create_client", side_effect=TimeoutError) as create:
            await bot.check_atlas_payment(pid, self.context, 42)
            await bot.check_atlas_payment(pid, self.context, 42)
        create.assert_called_once()
        self.assertEqual(db.get_atlas_order(pid)["status"], "atlas_review")

    async def test_manual_server_queues_only_after_payment(self):
        db.save_server("second", "Second", "", "", "", 1, server_type="manual")
        pid = self.save("service")
        self.assertFalse(db.get_pending_payments())
        await bot.check_atlas_payment(pid, self.context, 42)
        self.assertEqual([r[0] for r in db.get_pending_payments()], [pid])

    async def test_interrupted_delivery_alerts_admin_on_startup(self):
        pid = self.save("service")
        self.assertTrue(db.claim_atlas_payment(pid, "atlas_processing", 101234))
        self.context.bot.set_my_commands = AsyncMock()
        self.context.bot.set_chat_menu_button = AsyncMock()
        application = SimpleNamespace(bot=self.context.bot, job_queue=Mock())
        await bot.configure_bot(application)
        application.job_queue.run_repeating.assert_called_once()
        self.assertEqual(self.context.bot.send_message.await_args.kwargs["chat_id"], 1)
        self.assertEqual(db.get_atlas_order(pid)["status"], "atlas_review")
        self.assertFalse(db.interrupted_atlas_payments())

    async def test_purchase_uses_selected_offer_and_ignores_duplicate_click(self):
        self.enterContext(patch.object(config, "ALLOW_BUY", True))
        key = db.save_vpn_plan("Offer", 2, 100000, kind="paid", expiry_rule="10d")
        plan = db.get_vpn_plan(key)
        db.set_server_plan_active("second", plan["plan_id"], True)
        ref = db.get_server("second")["server_ref"]
        self.context.user_data["selected_server_id"] = "second"
        query = SimpleNamespace(message=SimpleNamespace(chat_id=42, message_id=33), edit_message_text=AsyncMock())
        await bot.handle_plan_selection(query, f"offer_{ref}_{plan['plan_id']}", 42, self.context)
        self.api.return_value = dict(orderId=51, trackingCode="abc", totalAmountToman=101234,
                                     paymentDeadlineAt="2099-01-01T00:00:00Z",
                                     customerStartLink="https://t.me/test/pay?startapp=test")
        for _ in range(2):
            await bot.handle_payment_method_choice(query, "pay_atlas", 42, self.context)
        self.api.assert_awaited_once()
        record = db.get_payment_record(1)
        self.assertEqual((record["server_id"], record["plan_gb"], record["expiry_rule"]), ("second", 2, "10d"))

    async def test_missing_manual_flag_is_not_paid_automatically(self):
        pid = self.save()
        self.api.return_value = dict(self.paid)
        del self.api.return_value["requiresManualDelivery"]
        await bot.check_atlas_payment(pid, self.context, 42)
        self.assertEqual(db.get_wallet_balance(42), 0)
        self.assertEqual(db.get_atlas_order(pid)["status"], "atlas_review")


class AtlasProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_all_gateway_operations_use_the_selected_route(self):
        proxy = "socks5://127.0.0.1:1080"
        self.enterContext(patch.object(config, "ATLASPAY_API_KEY", "synthetic"))
        self.enterContext(patch.object(config, "TELEGRAM_PROXY_URL", proxy))
        self.enterContext(patch.object(db, "atlas_settings", return_value={}))
        for enabled in (True, False):
            with patch.object(config, "ATLASPAY_USE_PROXY", enabled), patch.object(
                    atlaspay.httpx, "AsyncClient") as client:
                transport = client.return_value.__aenter__.return_value
                response = Mock()
                response.json.return_value = {"success": True}
                transport.request = AsyncMock(return_value=response)
                for method, path in [("POST", "/orders"), ("GET", "/orders/51"), ("POST", "/orders/51/verify"), ("GET", "/account")]:
                    await atlaspay.request(method, path)
                    client.assert_called_with(timeout=12, trust_env=False, proxy=proxy if enabled else None)

    def test_missing_proxy_blocks_configuration(self):
        with patch.dict("os.environ", ATLASPAY_USE_PROXY="true"), patch.object(config, "TELEGRAM_PROXY_URL", ""):
            with self.assertRaisesRegex(ValueError, "requires TELEGRAM_PROXY_URL"):
                config._use_telegram_proxy("ATLASPAY_USE_PROXY")
