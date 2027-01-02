# VPN Telegram Bot

A full-featured Telegram bot for managing VPN services through an XUI panel.

## Overview

This Telegram bot provides a user-friendly interface for managing VPN services. It allows users to create VPN accounts, manage their configurations, check usage statistics, request support, and make payments. Administrators can manage clients, respond to support tickets, and approve payment requests.

## Features

- **Multi-Server Architecture**: Add, edit, and manage multiple XUI servers directly from the bot's Admin Panel without touching configuration files.
- **User Management**: Create and manage VPN user accounts
- **VPN Configuration**: Generate, activate, and deactivate VPN configurations
- **Free Trial System**: Offer limited-time free trials to new users
- **Subscription Plans**: Various subscription plans with different durations and data limits
- **Payment Integration**: Process and verify payment requests
- **Support Ticketing**: In-bot support ticket system for user assistance
- **Admin Controls**: Comprehensive admin panel for managing users and configurations
- **Notification Service**: Automated notifications for expiring accounts and other important events
- **Usage Statistics**: Track and display user bandwidth usage

## Installation

1. Clone this repository
2. Install the required dependencies:
   ```
   pip install python-telegram-bot requests
   python3 -m venv ./venv
   source ./venv/bin/activate
   ```
3. Configure the settings in `config.py`

## Configuration

Edit the `config.py` file to set up your environment:

- `ADMIN_IDS`: List of Telegram user IDs with admin privileges
- `BOT_TOKEN`: Your Telegram bot token from BotFather
- `XUI_URL`: URL of your XUI panel
- `XUI_USERNAME`: XUI panel username
- `XUI_PASSWORD`: XUI panel password
- `INBOUND_ID`: XUI panel inbound ID
- `IPDOMAIN`: Server IP or domain
- `DOMAIN`: Your service domain
- `PORT`: Service port
- `HOST` & `SNI`: Additional connection settings if needed
- `DB_FILE`: Database filename
- `ALLOW_BUY`: Toggle to enable/disable purchase functionality

## Project Structure

- `bot.py`: Main bot application and command handlers
- `app.py`: Flask web application with user/admin panels
- `client_management.py`: Functions for managing VPN clients
- `config.py`: Configuration settings
- `database.py`: Database operations and schema
- `db_utils.py`: Database utility functions
- `menus.py`: Telegram inline keyboard menus
- `notification_service.py`: Automated notification system
- `xui_api.py`: API interactions with the XUI panel
- `templates/`: HTML templates for the web app
- `static/`: CSS for the web app

## Usage

1. Start the bot:
   ```
   python bot.py
   ```

2. Access the bot on Telegram and use the available commands:
   - `/start` - Initialize the bot
   - `/help` - Show help information
   - Additional commands as configured in the bot

## Web App Usage

### Telegram Mini App

Open **پنل سرویس‌ها** from the bot's chat menu or from its `/start` message. The Mini App shows your wallet balance, VPN services, usage, connection links, and plans on active servers. Purchases, gifts, renewals, wallet top-ups, and support continue in the existing bot chat.

#### Docker Compose

Set `BOT_TOKEN`, `BOT_ID` (the bot's Telegram username), and `MINI_APP_URL=https://vpn.example.com/mini-app` in `.env`. Point the public HTTPS virtual host at `http://127.0.0.1:5501` so it serves both the Mini App routes and their static assets.

Build the current source, then start the bot and Mini App from the same image.

```sh
docker build -t 3x-ui-telegram-bot:mini-app .
BOT_IMAGE=3x-ui-telegram-bot:mini-app docker compose up -d bot mini-app
```

Both services use the existing `bot_data` volume. Use the same Compose project as your current bot to keep its SQLite data. Add `web` to the command if you also want to start or update the Flask control panel.

#### Without Docker

Run the Mini App service with the same `BOT_TOKEN`, `BOT_ID` (the bot's Telegram username), `DB_FILE`, and local timezone as the bot. Both processes must point to the same SQLite file.

```sh
python -m pip install -r requirements-web.txt gunicorn
gunicorn --bind 127.0.0.1:5501 'mini_app:create_app()'
```

Proxy a public HTTPS hostname to port 5501, then set `MINI_APP_URL=https://vpn.example.com/mini-app` in the bot's environment and restart it. The bot registers the chat-menu button at startup. See [Telegram Mini Apps](https://core.telegram.org/bots/webapps).

For local development, run `python -m flask --app mini_app run --port 5501`. Opening `/mini-app` in a regular browser shows the Telegram launch prompt. Viewing account data requires signed launch data from Telegram.

### Flask web panel

The web dashboard and admin menu use the same keyboards and handlers as Telegram. The web panel keeps the current prompt in memory for up to 30 minutes per browser session. Keep one Gunicorn worker with multiple threads. Restarting the process closes open prompts. Order records and wallet balances stay in SQLite. Keep the bot running for Atlas Pay polling and scheduled notifications.

For a local check, run `python -m pip install -r requirements-web.txt` and `python app.py`, then open `http://127.0.0.1:5500/login`. Use HTTPS on a public host. Sign in with an existing web account. New accounts need an invite from **Admin → Web administration** after the first registration. Start the bot in Telegram before linking a numeric ID. Enter the one-time code sent to that private chat within five minutes. Existing linked accounts retain their ID. Only IDs in `ADMIN_IDS` receive the admin menu.

### Serve a domain over HTTPS

Point the domain at the VPS and choose an available HTTPS port. Obtain a matching certificate chain and unencrypted PEM key from your certificate provider. Keep them outside the repository. This setup serves existing files and does not issue or renew certificates.

In the existing Compose project, set these values in the private `.env`. Replace the domain and paths with yours. Optionally generate a persistent `WEB_SECRET_KEY` with `openssl rand -hex 32`. If omitted, sessions expire when the process restarts.

```dotenv
WEB_PORT=443
WEB_CERT_FILE=/etc/letsencrypt/live/panel.example.com/fullchain.pem
WEB_KEY_FILE=/etc/letsencrypt/live/panel.example.com/privkey.pem
BOT_IMAGE=3x-ui-telegram-bot:web-panel
```

Build from this checkout and run in the same project so the existing `bot_data` volume is reused.

```sh
docker build -t 3x-ui-telegram-bot:web-panel .
docker compose -f docker-compose.yml -f compose.https.yml up -d --pull never web bot
```

For a **Linux VPS with SOCKS listening on host 127.0.0.1**, use this command instead of the previous Compose command. The two optional host network files give the web and bot processes access to the host loopback interface. The web override requires Compose with support for `!reset`.

```sh
docker compose -f docker-compose.yml -f compose.https.yml -f compose.local-proxy.yml -f compose.web-local-proxy.yml up -d --pull never web bot
```

Visit `https://panel.example.com/login`. If port 443 is already used by a reverse proxy, keep TLS there and omit the HTTPS override, or choose another free HTTPS port and include it in the URL. Use the same Compose files for subsequent updates. After renewing certificates, repeat the corresponding command with `up -d --pull never --force-recreate web` to remount the new files. Missing or mismatched certificates stop HTTPS startup. Without Compose, set `WEB_TLS_CERT` and `WEB_TLS_KEY` to the process-visible paths and run `python web_server.py`.

## Admin Commands

Administrators have access to additional commands and functionality:
- Manage user accounts
- Process payment requests
- Respond to support tickets
- View system statistics
- Extend client subscriptions

## Security

- Access to admin functions is restricted to users with IDs listed in the `ADMIN_IDS` setting
- User data is stored in a local SQLite database

## Dependencies

- python-telegram-bot
- requests
- sqlite3 (built-in)

## License

This project is proprietary software. All rights reserved.

## Support

For support inquiries, contact the administrator through the bot's ticket system or directly through Telegram.
