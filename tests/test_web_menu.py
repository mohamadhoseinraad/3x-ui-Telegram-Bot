import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

import app
import bot
import config
import database as db
import menus
import web_menu
import web_server


class WebMenuTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        path = str(Path(folder) / "web.db")
        for module in (app, db, bot):
            self.enterContext(patch.object(module, "DB_FILE", path))
        self.enterContext(patch.multiple(config, ENV_SERVERS=[], TELEGRAM_DIRECT_PAY=True,
                                         ALLOW_BUY=True, ATLASPAY_API_KEY=""))
        self.enterContext(patch("xui_api.get_all_clients_multi_server", return_value=[]))
        self.enterContext(patch("db_utils.get_all_db_configs", return_value=[]))
        self.remote = self.enterContext(patch("web_menu.BrowserChat.remote", return_value=AsyncMock()))
        self.enterContext(patch.dict(web_menu._screens, clear=True))
        self.enterContext(patch.dict(web_menu._codes, clear=True))
        self.enterContext(patch.dict(app.app.config, TESTING=True))
        db.init_db()
        self.client = app.app.test_client()
        self.admin = config.ADMIN_IDS[0]
        self.user = self.admin + 1
        for uid in (self.user, self.admin):
            db.get_or_create_user(uid, "user", "Test", None)
        self.login(self.user)

    def login(self, uid):
        with self.client.session_transaction() as s:
            s.clear()
            s["user_id"] = uid
            s["csrf"] = "token"

    def post(self, action=None, **data):
        screen = web_menu._screens["token"]
        data.update(csrf="token", nonce=screen.nonce)
        if action:
            data["action"] = action
        return self.client.post("/menu", data=data, follow_redirects=True)

    def test_all_root_actions(self):
        for uid, path, keyboard in ((self.user, "/dashboard", menus.get_main_menu_keyboard()),
                                    (self.admin, "/admin", menus.get_admin_menu_keyboard())):
            self.login(uid)
            for row in keyboard.inline_keyboard:
                for button in row:
                    with self.subTest(button=button.callback_data):
                        page = self.client.get(path)
                        self.assertIn(button.callback_data, page.text)
                        result = self.post(button.callback_data)
                        self.assertEqual(result.status_code, 200)
                        self.assertEqual(result.request.path, "/menu")
                        self.assertTrue(web_menu._screens["token"].text)

    def test_scope_and_expired_buttons(self):
        self.assertEqual(self.client.get("/admin").status_code, 302)
        self.client.get("/dashboard")
        nonce = web_menu._screens["token"].nonce
        self.assertEqual(self.post("admin_cards").status_code, 403)
        self.assertEqual(self.client.post("/menu", data={"action": "wallet_menu"}).status_code, 403)
        self.post("wallet_menu")
        result = self.client.post("/menu", data=dict(action="wallet_menu", csrf="token", nonce=nonce))
        self.assertEqual(result.status_code, 409)

    def test_direct_topup_and_cancel(self):
        self.client.get("/dashboard")
        self.assertNotIn("wallet_topup", self.post("wallet_menu").text)
        db.add_payment_card("test", "test")
        for cancel in (True, False):
            self.client.get("/dashboard")
            self.post("wallet_menu")
            self.post("wallet_topup")
            self.assertIn("textarea", self.post(text="abc").text)
            self.assertIn("cancel_payment", self.post(text="50000").text)
            if cancel:
                self.post("cancel_payment")
                self.assertEqual(self.post(text="unrelated").status_code, 400)
                self.assertFalse(db.get_pending_payments())
            else:
                self.post(text="receipt")
                row = db.get_payment_record(db.get_pending_payments()[0][0])
                self.assertEqual(row["payment_type"], "wallet_topup")
                self.assertEqual(row["amount"], 50000)

    def test_selected_server_and_sales(self):
        key = db.save_vpn_plan("Web", 2, 100000, kind="paid", expiry_rule="10d")
        plan = db.get_vpn_plan(key)
        for sid in ("one", "two"):
            db.save_server(sid, sid, "https://example.invalid", "test", "", 1)
            db.set_server_plan_active(sid, plan["plan_id"], True)
        self.client.get("/buy")
        self.post("select_server_two")
        ref = db.get_server("two")["server_ref"]
        self.assertIn("pay_wallet", self.post(f"offer_{ref}_{plan['plan_id']}").text)
        self.assertEqual(web_menu._screens["token"].state["pending_order"]["server_id"], "two")
        self.login(self.admin)
        self.client.get("/admin")
        self.post("admin_buy_allow")
        self.post("admin_buy_allow_no")
        self.assertFalse(db.sales_enabled())

    def test_private_status_and_renewal(self):
        db.save_server("manual", "Manual", "", "", "", 1, server_type="manual")
        db.save_new_config(self.user, "test@manual", "test-id", 2, "manual")
        key = db.save_vpn_plan("Renew", 2, 100000, kind="paid", expiry_rule="10d")
        plan = db.get_vpn_plan(key)
        db.set_server_plan_active("manual", plan["plan_id"], True)
        service_id = db.get_user_configs_with_server(self.user)[0]["config_id"]
        url = f"/configs/{service_id}"
        self.assertIn(url, self.client.get("/configs").text)
        self.assertIn("extend_config", self.client.get(url).text)
        self.assertIn("extend_config", self.post("refresh_status").text)
        self.assertIn(f"renew_{plan['plan_id']}", self.post("extend_config").text)
        self.login(self.admin)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_admin_tools_and_broadcast_confirmation(self):
        self.login(self.admin)
        self.assertEqual(self.client.get("/admin/tools").status_code, 200)
        for length in ("bad", "10"):
            self.client.post("/admin/invite-codes/create", data={"csrf": "token", "code_length": length})
        self.assertEqual(len(db.list_invite_codes()), 1)
        self.client.get("/admin")
        self.post("admin_broadcast")
        self.assertEqual(self.post(text="test").status_code, 400)
        self.remote.assert_not_called()

    def test_web_atlas_keeps_receipt_button_and_escapes_text(self):
        response = dict(orderId=22, trackingCode="abc", totalAmountToman=51000,
                        paymentDeadlineAt="2099-01-01T00:00:00Z",
                        customerStartLink="https://t.me/test/pay?startapp=test",
                        receiptBotLink="https://t.me/test?start=test", cardNumber="0" * 16,
                        cardHolderName="<script>test</script>")
        with patch.object(config, "ATLASPAY_API_KEY", "synthetic"), patch("atlaspay.request", return_value=response):
            self.client.get("/dashboard")
            self.post("wallet_menu")
            self.post("atlas_topup")
            page = self.post(text="50000")
            self.assertIn("51,000", page.text)
            self.assertIn("0" * 16, page.text)
            self.assertNotIn("<script>test</script>", page.text)
            self.assertIn("atlas_check_1", page.text)
            self.assertIn(response["receiptBotLink"], page.text)

    def test_verified_link(self):
        self.client.get("/login")
        self.client.post("/login", data=dict(username=str(self.admin), password="test",
                         contact_info=str(self.admin), csrf="token"))
        with self.client.session_transaction() as s:
            self.assertLess(s["user_id"], 0)
            form = dict(csrf=s["csrf"], telegram_user_id=str(self.admin))
        with patch("web_menu.send_code") as send:
            self.client.post("/account/telegram-id", data=form)
        code = send.await_args.args[1]
        self.client.post("/account/telegram-id", data=dict(form, code="invalid"))
        self.assertEqual(self.client.get("/admin").status_code, 302)
        self.client.post("/account/telegram-id", data=dict(form, code=code))
        self.assertEqual(self.client.get("/admin").status_code, 200)

    def test_tls_pair_required(self):
        with patch.dict(os.environ, WEB_TLS_CERT="chain", WEB_TLS_KEY=""):
            with self.assertRaises(ValueError):
                web_server.tls_files()
