# Telegram through a local proxy

The bot uses outbound long polling. It needs no public webhook or inbound bot port.
Set `TELEGRAM_PROXY_URL` in the deployment's `.env` to an existing HTTP CONNECT
or SOCKS5 proxy that can reach Telegram. Leave it empty for normal operation.
The setting covers polling, replies, uploads and scheduled notifications.
3x-ui requests connect directly by default.

## Optional 3x-ui routing

Keep `XUI_USE_PROXY=false` for a panel on the same host. To reuse the Telegram
proxy for every panel, set `XUI_USE_PROXY=true` and leave `XUI_PROXY_SERVER_IDS`
empty. For mixed deployments, list only the remote server IDs from the servers
table, for example

```dotenv
XUI_USE_PROXY=true
XUI_PROXY_SERVER_IDS=remote1,remote2
```

This applies to login, client operations and traffic checks across the bot, web
panel and Mini App. Under `/admin` → **مدیریت سرورها**, select a server and enable SOCKS5 routing
to see its DNS control. Choose **تغییر به DNS محلی** to resolve on the bot host
or **تغییر به DNS پروکسی** to resolve through the proxy. **بازنشانی DNS** restores
the environment setting. Test login with **تست اتصال پنل**. These changes persist
in SQLite and apply on the next request without restarting the container.

SOCKS5 resolves names through the proxy by default. If the proxy cannot
resolve a panel correctly, set e.g. `XUI_LOCAL_DNS_SERVER_IDS=default,remote2`
and recreate the bot. Only these panel names are resolved by the local DNS
resolver. Connections still pass through SOCKS5 with HTTPS verification enabled. Use HTTPS for
remote panel URLs. A missing proxy URL prevents startup when enabled, and
failed proxy requests do not fall back to direct connections.

Recreate affected containers after changing settings. The Linux override below
only gives the bot access to host loopback. For web and Mini App access to the
same proxy, use a proxy reachable on their private Docker network as described
below. A loopback panel URL through a remote proxy points to the proxy's host.

## Linux host with a loopback proxy

For a SOCKS5 listener on the same host, check the upstream route first.
An HTTP response from Telegram confirms connectivity. No bot token is needed.

```sh
curl --proxy socks5h://127.0.0.1:1080 --max-time 15 -sS -o /dev/null -w '%{http_code}\n' https://api.telegram.org/
```

Set this in `.env` (use `socks5` for the bot).

```dotenv
TELEGRAM_PROXY_URL=socks5://127.0.0.1:1080
```

For HTTP CONNECT use e.g. `http://127.0.0.1:8080`. Keep the listener private.
A local listener that uses the same blocked direct route will need an upstream
that can reach Telegram. The panel management URL is separate from the proxy.

Use an image built from this revision. From the directory containing both Compose
files, start the polling service with the Linux host network override.

```sh
docker compose -f docker-compose.yml -f compose.local-proxy.yml up -d --force-recreate bot
docker compose logs --tail=50 bot
```

Use the same file flags for subsequent Compose updates. The override gives only
the bot access to the host network, including other loopback services. The web
and mini-app containers keep their bridge networks, so their panel URL must
remain reachable from those networks. Send /start to check polling and replies.
Run only one polling instance per token.

## Proxy on a shared Docker network

Use the proxy service name and internal port, e.g. `socks5://proxy:1080`, and
omit the host network override. Recreate the bot after editing the environment.
For authenticated proxies, URL-encode credentials and keep them out of source control.
