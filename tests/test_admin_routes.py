import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import atlaspay
import bot
import config
import database as db
import menus
import xui_api


class AdminRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(db, "DB_FILE", Path(folder) / "test.db"))
        self.enterContext(patch.object(config, "ENV_SERVERS", []))
        self.enterContext(patch.object(bot, "ADMIN_IDS", [1]))
        self.enterContext(patch.dict(xui_api._server_sessions, clear=True))
        self.enterContext(patch.multiple(config, ATLASPAY_API_KEY="test", ATLASPAY_USE_PROXY=False,
                                        XUI_USE_PROXY=False, TELEGRAM_PROXY_URL="socks5://localhost:1080"))
        db.init_db()
        for sid in ("test_1", "test_2"):
            db.save_server(sid, sid, "https://test.invalid", "test", "", 1)
        self.ref = db.get_server("test_1")["server_ref"]
        self.context = SimpleNamespace(user_data={})

    async def click(self, data, uid=1):
        query = SimpleNamespace(data=data, answer=AsyncMock(), edit_message_text=AsyncMock(),
                                from_user=SimpleNamespace(id=uid))
        await bot.callback_handler(SimpleNamespace(callback_query=query), self.context)
        return query

    async def test_admin_only(self):
        for action in ("admin_atlas_off", "admin_atlas_proxy", f"admin_server_route_1_{self.ref}"):
            await self.click(action, uid=42)
        self.assertEqual(db.atlas_settings(), {})
        self.assertIsNone(db.get_server("test_1")["use_proxy"])

    async def test_atlas_persistence(self):
        await self.click("admin_atlas_off")
        await self.click("admin_atlas_proxy")
        db.init_db()
        self.assertFalse(atlaspay.eligible(50000))
        self.assertTrue(atlaspay.use_proxy())
        self.assertEqual(len(menus.get_wallet_keyboard().inline_keyboard), 2)
        await self.click("admin_atlas_on")
        await self.click("admin_atlas_direct")
        self.assertTrue(atlaspay.eligible(50000))
        self.assertFalse(atlaspay.use_proxy())
        await self.click("admin_atlas_env")
        self.assertNotIn("atlas_proxy", db.atlas_settings())

    async def test_per_server_route_refresh_and_reset(self):
        old, _ = xui_api._get_session("test_1")
        query = await self.click(f"admin_server_route_1_{self.ref}")
        buttons = query.edit_message_text.await_args.kwargs["reply_markup"].inline_keyboard
        self.assertTrue(all(len(b.callback_data.encode()) <= 64 for r in buttons for b in r))
        db.init_db()
        new, _ = xui_api._get_session("test_1")
        self.assertIsNot(old, new)
        self.assertEqual(new.proxies["https"], "socks5h://localhost:1080")
        self.assertEqual(xui_api._get_session("test_2")[0].proxies, {})
        await self.click(f"admin_server_route_0_{self.ref}")
        self.assertFalse(xui_api._get_session("test_1")[0].proxies)
        await self.click(f"admin_server_route_env_{self.ref}")
        self.assertIsNone(db.get_server("test_1")["use_proxy"])

    async def test_missing_proxy_and_connection_test(self):
        with patch.object(config, "TELEGRAM_PROXY_URL", ""):
            await self.click("admin_atlas_proxy")
            await self.click(f"admin_server_route_1_{self.ref}")
        self.assertFalse(atlaspay.use_proxy())
        self.assertIsNone(db.get_server("test_1")["use_proxy"])
        with patch.object(bot, "login_to_xui", return_value=True) as login:
            await self.click(f"admin_server_test_{self.ref}")
            login.assert_called_once_with("test_1", force=True)

    async def test_local_dns_only_for_selected_proxied_server(self):
        with patch.object(config, "XUI_LOCAL_DNS_SERVER_IDS", {"test_1"}):
            for sid in ("test_1", "test_2"):
                db.set_server_proxy(sid, True)
            local = xui_api._get_session("test_1")[0]
            remote = xui_api._get_session("test_2")[0]
            self.assertEqual(local.proxies["https"], "socks5://localhost:1080")
            self.assertEqual(remote.proxies["https"], "socks5h://localhost:1080")

    async def test_dns_controls_persist_refresh_and_restore_environment(self):
        with patch.object(config, "XUI_LOCAL_DNS_SERVER_IDS", {"test_1"}):
            await self.click(f"admin_server_route_1_{self.ref}")
            old = xui_api._get_session("test_1")[0]
            self.assertEqual(old.proxies["https"], "socks5://localhost:1080")
            await self.click(f"admin_server_dns_0_{self.ref}", uid=42)
            self.assertIsNone(db.get_server("test_1")["local_dns"])
            query = await self.click(f"admin_server_dns_0_{self.ref}")
            db.init_db()
            self.assertEqual(db.get_server("test_1")["local_dns"], 0)
            self.assertIsNone(db.get_server("test_2")["local_dns"])
            new = xui_api._get_session("test_1")[0]
            self.assertIsNot(new, old)
            self.assertEqual(new.proxies["https"], "socks5h://localhost:1080")
            buttons = query.edit_message_text.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertIn(f"admin_server_dns_env_{self.ref}", [b.callback_data for r in buttons for b in r])
            await self.click(f"admin_server_dns_env_{self.ref}")
            self.assertIsNone(db.get_server("test_1")["local_dns"])
            self.assertEqual(xui_api._get_session("test_1")[0].proxies["https"], "socks5://localhost:1080")

    async def test_dns_only_on_socks_routes(self):
        await self.click(f"admin_server_dns_1_{self.ref}")
        self.assertIsNone(db.get_server("test_1")["local_dns"])
        await self.click(f"admin_server_route_1_{self.ref}")
        with patch.object(config, "TELEGRAM_PROXY_URL", "http://localhost:8080"):
            query = await self.click(f"admin_server_dns_1_{self.ref}")
            self.assertIsNone(db.get_server("test_1")["local_dns"])
            buttons = query.edit_message_text.await_args.kwargs["reply_markup"].inline_keyboard
            self.assertFalse(any("dns_" in b.callback_data for r in buttons for b in r))

    async def test_atlas_connection_test_is_admin_only_and_private(self):
        with patch.object(atlaspay, "request", return_value={"private": "hidden"}) as request:
            await self.click("admin_atlas_test", uid=42)
            request.assert_not_awaited()
            query = await self.click("admin_atlas_test")
            request.assert_awaited_once_with("GET", "/account")
            self.assertNotIn("hidden", query.edit_message_text.await_args.args[0])
            self.assertEqual(db.atlas_settings(), {})
