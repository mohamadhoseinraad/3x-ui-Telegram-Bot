"""Public Telegram Mini App, served separately from the Flask control panel."""

import hashlib
import hmac
import json
import re
import time
from datetime import datetime
from urllib.parse import parse_qsl

from flask import Flask, abort, g, render_template, request
from requests import RequestException

import config
from database import (
    get_all_servers,
    get_manual_config_expiry,
    get_server,
    get_service_policy,
    get_user_configs_with_server,
    get_wallet_balance,
    init_db,
)
from menus import build_vpn_plans
from service_links import generate_sub_link, generate_vless_link
from translations import translate
from xui_api import get_client_status


def validate_init_data(raw, token):
    """Return the signed Telegram user ID for a recent launch."""
    if not isinstance(raw, str) or not raw or not token:
        return None

    try:
        pairs = parse_qsl(raw, strict_parsing=True, errors="strict", max_num_fields=32)
        fields = dict(pairs)
        received_hash = fields.pop("hash", "")
        if len(pairs) != len(fields) + 1 or not re.fullmatch(r"[a-f0-9]{64}", received_hash):
            return None

        check_string = "\n".join(f"{key}={value}" for key, value in sorted(fields.items()))
        secret = hmac.digest(b"WebAppData", token.encode(), hashlib.sha256)
        calculated_hash = hmac.new(secret, check_string.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(calculated_hash, received_hash):
            return None

        age = time.time() - int(fields["auth_date"])
        if not -30 <= age <= 3600:
            return None

        user = json.loads(fields["user"])
        user_id = user.get("id") if isinstance(user, dict) else None
        if type(user_id) is int and 0 < user_id < 2 ** 52:
            return user_id
    except (ValueError, KeyError, OverflowError):
        return None
    return None


def plan_catalog():
    policy = get_service_policy()
    cap = policy["max_config_gb"]
    catalog = []
    for server in get_all_servers():
        plans = []
        for kind, action in (("paid", "offer"), ("gift", "gift")):
            for plan in build_vpn_plans(policy, server_id=server["server_id"], kind=kind).values():
                if cap > 0 and plan["gb"] > cap:
                    continue
                rule = plan["expiry_rule"]
                plans.append({
                    **plan,
                    "days": int(rule[:-1]) if rule.endswith("d") else None,
                    "start": f"mini_{action}_{server['server_ref']}_{plan['plan_id']}",
                })
        if plans:
            catalog.append((server["name"], plans))
    return catalog


def create_app():
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
    bot_name = config.BOT_ID.lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_]{5,32}", bot_name):
        raise ValueError("Set BOT_ID to the Telegram bot username before running the Mini App")
    if not config.BOT_TOKEN:
        raise ValueError("Set BOT_TOKEN before running the Mini App")
    init_db()

    @app.context_processor
    def mini_app_context():
        lang = g.get("lang", "fa")
        return {
            "lang": lang,
            "dir": "rtl" if lang == "fa" else "ltr",
            "t": lambda key, **kwargs: translate(key, lang, **kwargs),
            "bot_url": f"https://t.me/{bot_name}",
        }

    @app.before_request
    def authenticate():
        g.lang = "en" if request.args.get("lang") == "en" else "fa"
        if request.endpoint in {"mini_app_dashboard", "mini_app_service"}:
            payload = request.get_json(silent=True)
            raw = payload.get("init_data") if isinstance(payload, dict) else None
            g.user_id = validate_init_data(raw, config.BOT_TOKEN)
            if g.user_id is None:
                abort(401)

    @app.after_request
    def secure_response(response):
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self' https://telegram.org; "
            "style-src 'self'; connect-src 'self'; img-src 'self' data:; "
            "base-uri 'none'; form-action 'none'"
        )
        return response

    @app.get("/mini-app")
    def mini_app_home():
        return render_template("mini_app.html")

    @app.post("/mini-app/dashboard")
    def mini_app_dashboard():
        return render_template(
            "mini_app_dashboard.html",
            services=get_user_configs_with_server(g.user_id),
            balance=get_wallet_balance(g.user_id),
            catalog=plan_catalog(),
        )

    @app.post("/mini-app/services/<int:config_id>")
    def mini_app_service(config_id):
        service = next(
            (item for item in get_user_configs_with_server(g.user_id) if item["config_id"] == config_id),
            None,
        )
        if service is None:
            abort(404)

        server_id = service["server_id"]
        server = get_server(server_id) if server_id else None
        status = None
        expiry_ms = None
        vless = subscription = None
        if server and server["type"] == "manual":
            expiry_ms = get_manual_config_expiry(service["email"], g.user_id, server_id)
        elif server:
            try:
                status = get_client_status(server_id, service["email"])
            except RequestException:
                app.logger.warning("Could not retrieve Mini App service usage from the panel")
            vless = generate_vless_link(service["client_id"], service["email"], server_id)
            if status:
                expiry_ms = status["expiry_time_ms"]
                if status["subId"]:
                    subscription = generate_sub_link(status["subId"], server_id)

        return render_template(
            "mini_app_service.html",
            status=status,
            manual=bool(server and server["type"] == "manual"),
            expiry=datetime.fromtimestamp(expiry_ms / 1000).strftime("%Y-%m-%d %H:%M")
            if expiry_ms and expiry_ms > 0 else None,
            vless=vless,
            subscription=subscription,
        )

    return app
