import asyncio
import unittest
from unittest.mock import patch

from telegram.error import NetworkError

import bot
import notification_service


class TelegramProxyTests(unittest.IsolatedAsyncioTestCase):
    async def test_polling_replies_and_notifications_use_proxy(self):
        requests = []

        async def reject_tunnel(reader, writer):
            requests.append(await reader.readline())
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            writer.close()
            await writer.wait_closed()

        async with await asyncio.start_server(reject_tunnel, "127.0.0.1", 0) as proxy:
            url = f"http://127.0.0.1:{proxy.sockets[0].getsockname()[1]}"
            for module in (bot, notification_service):
                self.enterContext(patch.object(module, "BOT_TOKEN", "123:test"))
                self.enterContext(patch.object(module, "TELEGRAM_PROXY_URL", url))
            client = bot.build_application().bot
            notifier = notification_service.build_notification_bot()
            for request in (client._request[0], client.request, notifier.request):
                self.addAsyncCleanup(request.shutdown)
                with self.assertRaises(NetworkError):
                    await request.post("https://telegram.invalid/test")
            self.assertEqual(requests, [b"CONNECT telegram.invalid:443 HTTP/1.1\r\n"] * 3)

    async def test_socks_and_direct_setup(self):
        for url in ("socks5://127.0.0.1:1080", ""):
            with patch.object(bot, "BOT_TOKEN", "123:test"), patch.object(bot, "TELEGRAM_PROXY_URL", url):
                client = bot.build_application().bot
                await client.request.shutdown()
                await client._request[0].shutdown()
