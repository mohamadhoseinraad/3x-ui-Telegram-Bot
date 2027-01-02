import json
import tempfile
import unittest
from unittest.mock import Mock, patch

import requests

import app
import database
import xui_api as api

GB = 1024 ** 3
EXPIRY = 2000000000000
TRAFFIC = dict(total=3 * GB, up=GB, down=0, enable=True, expiryTime=EXPIRY)
CLIENT = dict(id=12, uuid="test-uuid", email="user@vpn", totalGB=3 * GB,
              subId="original", flow="vision", allowedIPs="")


def reply(obj=None, code=200, success=True):
    response = requests.Response()
    response.status_code = code
    response._content = json.dumps(dict(success=success, obj=obj)).encode()
    return response


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(api._server_sessions, clear=True))
        self.enterContext(patch.object(api, "get_server", side_effect=lambda sid: dict(
            url=f"https://{sid}.invalid/base/", username="test", password="test", inbound_id=7)))
        self.sessions = self.enterContext(patch.object(api.requests, "Session"))

    def panel(self, *gets):
        session = Mock(headers={})
        session.get.side_effect = gets
        session.post.return_value = reply()
        self.sessions.return_value = session
        return session

    def test_mixed_servers(self):
        missing = reply(code=404)
        legacy = self.panel(missing, missing, reply(TRAFFIC))
        self.assertEqual(api.get_client_status("old", "user@vpn")["remaining_gb"], 2)
        self.assertTrue(legacy.get.call_args.args[0].endswith("/inbounds/getClientTraffics/user%40vpn"))
        modern = self.panel(reply("first"), reply("second"), reply([]))
        uid, error = api.create_client("new", "user@vpn", GB, EXPIRY)
        self.assertIsNone(error)
        self.assertEqual(modern.headers["X-CSRF-Token"], "second")
        self.assertTrue(modern.post.call_args.args[0].endswith("/base/panel/api/clients/add"))
        payload = modern.post.call_args.kwargs["json"]
        self.assertEqual(payload["inboundIds"], [7])
        self.assertEqual(payload["client"]["id"], uid)
        self.assertEqual(payload["client"]["totalGB"], GB)
        api.create_client("old", "user@vpn", GB, EXPIRY)
        self.assertTrue(legacy.post.call_args.args[0].endswith("/inbounds/addClient"))
        self.assertNotIn("X-CSRF-Token", legacy.headers)

    def test_early_three_with_legacy_routes(self):
        session = self.panel(reply("token"), reply("rotated"), reply(code=404), reply(TRAFFIC))
        self.assertEqual(api.extend_client("early", "user@vpn", "uuid", 2, EXPIRY), (True, None))
        self.assertTrue(session.post.call_args.args[0].endswith("/inbounds/updateClient/uuid"))
        client = json.loads(session.post.call_args.kwargs["json"]["settings"])["clients"][0]
        self.assertEqual(client["totalGB"], 5 * GB)
        self.assertEqual(session.headers["X-CSRF-Token"], "rotated")

    def test_modern_list_renew_and_delete(self):
        shared = dict(CLIENT, inboundIds=[7, 8], traffic=TRAFFIC)
        single = dict(shared, inboundIds=[7])
        rows = [shared, dict(shared, inboundIds=[9])]
        session = self.panel(reply("a"), reply("b"), reply([]), reply(rows), reply(TRAFFIC),
                             reply(dict(client=CLIENT, inboundIds=[7, 8])), reply(rows), reply([single]))
        clients = api.get_all_clients("new")
        self.assertEqual([c["id"] for c in clients], ["test-uuid"])
        self.assertEqual(clients[0]["remaining_gb"], 2)
        self.assertEqual(api.extend_client("new", "user@vpn", "test-uuid", 2, EXPIRY), (True, None))
        self.assertTrue(session.post.call_args.args[0].endswith("/clients/update/user%40vpn"))
        payload = session.post.call_args.kwargs["json"]
        self.assertEqual((payload["id"], payload["subId"], payload["totalGB"]),
                         ("test-uuid", "original", 5 * GB))
        self.assertTrue(api.delete_client("new", "test-uuid")[0])
        self.assertTrue(session.post.call_args.args[0].endswith("/clients/user%40vpn/detach"))
        self.assertEqual(session.post.call_args.kwargs["json"], {"inboundIds": [7]})
        self.assertTrue(api.delete_client("new", "test-uuid")[0])
        self.assertTrue(session.post.call_args.args[0].endswith("/clients/del/user%40vpn"))

    def test_rejected_login_and_uncertain_create(self):
        session = self.panel(reply(code=404))
        session.post.return_value = reply(success=False)
        self.assertFalse(api.login_to_xui("old"))
        session = self.panel(reply("a"), reply("b"), reply([]))
        session.post.side_effect = [reply(), requests.Timeout()]
        with self.assertRaises(api.ClientCreationUncertain):
            api.create_client("new", "user@vpn", GB, EXPIRY, require_confirmed_result=True)
        self.assertEqual(session.post.call_count, 2)

    def test_web_renewal_uses_owner_server_and_quota(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(database, "DB_FILE", directory + "/db"))
        database.init_db()
        for sid in ("old", "new"):
            database.save_server(sid, sid, "https://test.invalid", "test", "test", 7)
        database.get_or_create_user(42, "test", "Test", None)
        database.save_new_config(42, "user@vpn", "test-uuid", 3, "new")
        payment = database.save_payment_request(42, "test", "test", "extension", 50000,
                                                "user@vpn", "test-uuid", plan_gb=2, expiry_rule="10d")
        client = app.app.test_client()
        self.enterContext(patch.object(app, "ADMIN_IDS", [1]))
        with client.session_transaction() as session:
            session["user_id"] = 1
            session["csrf"] = "test"
        with patch.object(app, "get_client_status", return_value=dict(total_gb=3, expiry_time_ms=EXPIRY)), \
                patch.object(app, "extend_client", return_value=(True, None)) as renew:
            self.assertEqual(client.post(f"/admin/pending/{payment}/approve", data={"csrf": "test"}).status_code, 302)
            renew.assert_called_once_with("new", "user@vpn", "test-uuid", 2, EXPIRY + 864000000)
        self.assertEqual(database.get_payment_record(payment)["status"], "approved")

    def test_refresh_after_forbidden(self):
        session = self.panel(reply("a"), reply("b"), reply([]), reply(code=403),
                             reply("c"), reply("d"), reply([]), reply(TRAFFIC))
        self.assertEqual(api.get_client_status("new", "user@vpn")["remaining_gb"], 2)
        self.assertEqual(session.post.call_count, 2)
        self.assertEqual(session.headers["X-CSRF-Token"], "d")

    def test_web_purchase_keeps_selected_server(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(database, "DB_FILE", directory + "/db"))
        database.init_db()
        database.get_or_create_user(42, "test", "Test", None)
        payment = database.save_payment_request(42, "test", "test", "web", 50000,
                                                plan_gb=3, server_id="new", expiry_rule="10d")
        client = app.app.test_client()
        self.enterContext(patch.object(app, "ADMIN_IDS", [1]))
        with client.session_transaction() as session:
            session["user_id"] = 1
            session["csrf"] = "test"
        with patch.object(app, "create_client", return_value=("test-uuid", None)) as create:
            for _ in range(2):
                self.assertEqual(client.post(f"/admin/pending/{payment}/approve", data={"csrf": "test"}).status_code, 302)
            create.assert_called_once()
            self.assertEqual(create.call_args.args[0], "new")
            self.assertEqual(create.call_args.args[2], 3 * GB)
        self.assertEqual(database.get_config_by_client_id("test-uuid")["server_id"], "new")


class PanelProxyTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(api._server_sessions, clear=True))
        self.enterContext(patch.object(api, "get_server", return_value={"url": "https://panel.invalid"}))
        self.enterContext(patch.object(api.config, "XUI_PROXY_SERVER_IDS", set()))
        self.enterContext(patch.object(api.config, "TELEGRAM_PROXY_URL", "socks5://127.0.0.1:1080"))

    def routes(self, sid):
        session, _ = api._get_session(sid)
        self.addCleanup(session.close)
        self.assertFalse(session.trust_env)
        return session.proxies

    @patch.object(api.config, "XUI_USE_PROXY", False)
    def test_telegram_only(self):
        self.assertEqual(self.routes("local"), {})

    @patch.object(api.config, "XUI_USE_PROXY", True)
    def test_selected_panels_with_remote_dns(self):
        api.config.XUI_PROXY_SERVER_IDS.add("remote")
        self.assertEqual(self.routes("local"), {})
        proxy = "socks5h://127.0.0.1:1080"
        self.assertEqual(self.routes("remote"), {"http": proxy, "https": proxy})

    @patch.object(api.config, "XUI_USE_PROXY", True)
    @patch.object(api.config, "TELEGRAM_PROXY_URL", "http://127.0.0.1:8080")
    def test_http_proxy_for_all_panels(self):
        for sid in ("one", "two"):
            self.assertEqual(self.routes(sid), {"http": api.config.TELEGRAM_PROXY_URL,
                                               "https": api.config.TELEGRAM_PROXY_URL})
