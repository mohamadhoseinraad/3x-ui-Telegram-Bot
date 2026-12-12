# AGENTS.md

## Repository map

The Telegram bot and Flask panel run as separate Python processes and share a SQLite database. Both manage VPN services, payments, and support tickets. The Telegram bot owns the current multi-server workflows.

| Area | Start with |
| --- | --- |
| Telegram commands, callback dispatch, purchases, wallet, and support | `bot.py`, `menus.py` |
| Telegram admin client listing, assignments, and deletion | `client_management.py` |
| Flask routes, sessions, and admin panel | `app.py`, [template guidance](templates/AGENTS.md), [stylesheet guidance](static/AGENTS.md) |
| Schema, migrations, and shared queries | `database.py`, `db_utils.py` |
| 3x-ui HTTP calls and scheduled expiry notices | `xui_api.py`, `notification_service.py` |
| Environment settings and packaging | `config.py`, `envExample.txt`, `requirements-web.txt`, `Dockerfile`, `docker-compose.yml`, [workflow guidance](.github/workflows/AGENTS.md) |

Read [the application development guide](docs/development.md) before changing Telegram routing, Flask integrations, persistence, payments, server selection, or expiry. It records current data contracts and local checks.

## Working in this repository

- When changing a shared helper, inspect callers in both `bot.py` and `app.py`. Preserve existing row shapes, stored payment fields, and legacy database behavior unless the task changes those contracts.
- Match the Docker runtime with Python 3.12. Install local dependencies with `python -m pip install -r requirements-web.txt schedule`. The bot imports `schedule` at startup, and Flask imports Telegram keyboard helpers through `menus.py`.
- `python bot.py` initializes SQLite, starts expiry notifications, and polls Telegram. Use a test bot token and test server for live checks.
- `python app.py` initializes SQLite and runs the Flask development server on port **5500** with debug enabled. For isolated verification, use Flask's test client as shown in the development guide.
- `config.py` reads `.env` from the process working directory and gives existing environment variables precedence. Load settings before importing application modules. Use a temporary `DB_FILE`, synthetic settings, and mocked Telegram and panel calls for local verification. Keep local credentials, database contents, receipt details, and generated service URLs out of changes and tool output.
- Run the relevant smoke checks in the development guide. The Telegram plan tests use a temporary SQLite database and mock outbound requests.
