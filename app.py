"""
Web application for managing VPN services with the same core flows as the Telegram bot.
"""

import logging
import os
import secrets
import random
import re
import sqlite3
import string
import time
from datetime import datetime
from functools import wraps

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

import web_menu
import config
import database as db
from config import ADMIN_IDS, BOT_ID, DB_FILE
from plan_expiry import plan_expiry_ms
from service_links import generate_sub_link, generate_vless_link
from database import (
    add_ticket_message,
    consume_invite_code,
    close_ticket,
    create_invite_code,
    create_ticket,
    get_all_configs_with_users,
    get_invite_code,
    get_web_account,
    get_payment_record,
    get_pending_payments,
    reject_gift_request,
    get_ticket_conversation,
    save_vpn_plan,
    delete_vpn_plan,
    get_config_by_client_id,
    get_user_tickets,
    has_web_accounts,
    get_service_policy,
    update_app_settings,
    list_invite_codes,
    init_db,
    save_new_config,
    save_web_account,
    link_web_account_to_telegram_id,
    update_config_active_status,
    update_config_total_gb,
    adjust_wallet_balance,
    update_payment_status,
    update_ticket_status,
    update_web_account_login,
    verify_ticket_access,
    credit_referral_bonus_if_first_service_purchase,
)
from db_utils import delete_config_by_client_id, get_all_db_configs
from xui_api import (
    create_client, default_server_id, delete_client, extend_client,
    get_all_clients_multi_server, get_client_status,
)
from translations import translate
logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(name)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)
logging.getLogger("httpx").setLevel(logging.WARNING)

app = Flask(__name__)
app.secret_key = os.getenv("WEB_SECRET_KEY") or secrets.token_hex(32)
app.config.update(SESSION_COOKIE_SAMESITE="Lax", SESSION_COOKIE_SECURE=bool(os.getenv("WEB_TLS_CERT")),
                  MAX_CONTENT_LENGTH=10 * 1024 * 1024)


@app.before_request
def protect_forms():
    if request.endpoint == "static":
        return
    if session.get("web_username") and current_user_id() is not None:
        account = get_web_account(session["web_username"])
        if not account or account["linked_user_id"] != current_user_id():
            session.clear()
            return redirect(url_for("login"))
    if request.method == "POST":
        if not session.get("csrf") or request.form.get("csrf") != session["csrf"]:
            abort(403)
    session.setdefault("csrf", secrets.token_urlsafe(32))


@app.after_request
def private_pages(response):
    if request.endpoint != "static":
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
    return response


@app.context_processor
def inject_globals():
    lang = session.get("lang", "fa")
    dir = "rtl" if lang == "fa" else "ltr"

    def t(key, **kwargs):
        return translate(key, lang, **kwargs)

    return {"ADMIN_IDS": ADMIN_IDS, "BOT_ID": BOT_ID, "mini_enabled": bool(config.MINI_APP_URL), "t": t, "lang": lang, "dir": dir}


@app.route('/set-lang/<lang>')
def set_lang(lang):
    if lang not in ("en", "fa"):
        abort(404)
    session['lang'] = lang
    return redirect(request.referrer or url_for('dashboard'))


def random_suffix(length=6):
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=length))


def current_user_id():
    return session.get("user_id")


def is_admin():
    uid = current_user_id()
    return uid in ADMIN_IDS if uid is not None else False


def login_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if current_user_id() is None:
            return redirect(url_for("login"))
        return func(*args, **kwargs)

    return wrapper


def admin_required(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        if not is_admin():
            flash("You do not have access to admin features.", "error")
            return redirect(url_for("dashboard"))
        return func(*args, **kwargs)

    return wrapper


def _parse_plan_gb(plan_name):

    if not plan_name:
        return 0

    # Normalize Persian/Arabic digits to ASCII
    persian_digits = "۰۱۲۳۴۵۶۷۸۹"
    arabic_digits = "٠١٢٣٤٥٦٧٨٩"
    trans = {}
    for i, d in enumerate(persian_digits):
        trans[ord(d)] = ord(str(i))
    for i, d in enumerate(arabic_digits):
        trans[ord(d)] = ord(str(i))
    normalized = plan_name.translate(trans)

    # Look for an explicit GB marker near a number (e.g. '10 گیگ', '10GB')
    m = re.search(r'(\d+(?:[.,]\d+)?)\s*(?:گیگابایت|گیگاب|گیگ|GB|G)\b', normalized, re.IGNORECASE)
    if m:
        return float(m.group(1).replace(',', '.'))

    # Fallback: take the first standalone number token found
    m = re.search(r'(\d+(?:[.,]\d+)?)', normalized)
    if m:
        return float(m.group(1).replace(',', '.'))

    return 0


def _db_connection():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def _create_web_only_user(username):
    conn = _db_connection()
    try:
        cursor = conn.cursor()
        cursor.execute("SELECT MIN(user_id) AS min_user_id FROM users WHERE user_id < 0")
        row = cursor.fetchone()
        next_user_id = -1 if row is None or row["min_user_id"] is None else row["min_user_id"] - 1

        cursor.execute(
            "INSERT INTO users (user_id, username, first_name, last_name) VALUES (?, ?, ?, ?)",
            (next_user_id, username, username, None),
        )
        conn.commit()
        return next_user_id
    finally:
        conn.close()


@app.route("/")
def home():
    if current_user_id() is None:
        return redirect(url_for("login"))
    return redirect(url_for("dashboard"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip() or None
        password = request.form.get("password", "")
        invite_code = request.form.get("invite_code", "").strip().upper() or None

        if not username or not password:
            flash("Username and password are required.", "error")
            return render_template("login.html")

        account = get_web_account(username)
        linked_user_id = None

        if account:
            if not check_password_hash(account["password_hash"], password):
                flash("Invalid username or password.", "error")
                return render_template("login.html")

            linked_user_id = account["linked_user_id"]
            if linked_user_id is None:
                linked_user_id = _create_web_only_user(username)

            update_web_account_login(username, linked_user_id=linked_user_id)
        else:
            bootstrap_mode = not has_web_accounts()

            if not invite_code and not bootstrap_mode:
                flash("Invite code is required to create a new account.", "error")
                return render_template("login.html")

            if not bootstrap_mode:
                invite_record = get_invite_code(invite_code)
                if not invite_record or not invite_record["is_active"] or invite_record["used_at"]:
                    flash("Invalid or already used invite code.", "error")
                    return render_template("login.html")

            linked_user_id = _create_web_only_user(username)

            password_hash = generate_password_hash(password)
            save_web_account(username, password_hash, linked_user_id=linked_user_id)

            if not bootstrap_mode:
                if not consume_invite_code(invite_code, username, linked_user_id):
                    flash("Invite code could not be consumed. Please try again.", "error")
                    return render_template("login.html")

        session.pop("link_target", None)
        session["csrf"] = secrets.token_urlsafe(32)
        session["user_id"] = linked_user_id
        session["username"] = username
        session["web_username"] = username
        flash("Signed in successfully.", "success")
        return redirect(url_for("dashboard"))

    return render_template("login.html")


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been signed out.", "success")
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    return web_menu.menu_page()


@app.route("/menu", methods=["GET", "POST"])
@login_required
def web_interact():
    return web_menu.interact()


@app.route("/account/telegram-id", methods=["POST"])
@login_required
def update_telegram_user_id():
    web_username = session.get("web_username") or session.get("username")
    telegram_user_id_raw = request.form.get("telegram_user_id", "").strip()

    if not web_username:
        flash("Unable to resolve the current web account.", "error")
        return redirect(url_for("dashboard"))

    if not re.fullmatch(r"[0-9]{1,19}", telegram_user_id_raw):
        flash("Telegram user id must be a numeric value.", "error")
        return redirect(url_for("dashboard"))

    telegram_user_id = int(telegram_user_id_raw)
    if current_user_id() > 0 or not 0 < telegram_user_id < 2**63:
        abort(400)
    code = "" if "resend" in request.form else request.form.get("code", "").strip()
    if not web_menu.verify_link(telegram_user_id, code):
        return redirect(url_for("dashboard"))
    success, result = link_web_account_to_telegram_id(web_username, telegram_user_id)
    if not success:
        flash(result, "error")
        return redirect(url_for("dashboard"))

    session.pop("link_target", None)
    session["csrf"] = secrets.token_urlsafe(32)
    session["user_id"] = telegram_user_id
    flash("Telegram user id linked successfully.", "success")
    return redirect(url_for("dashboard"))


@app.route("/configs")
@login_required
def configs_view():
    uid = current_user_id()
    services = db.get_user_configs_with_server(uid)
    for service in services:
        sid = service["server_id"] or default_server_id()
        server = db.get_server(sid)
        if not server:
            continue
        if server["type"] == "manual":
            expiry = db.get_manual_config_expiry(service["email"], uid, sid)
            if expiry:
                service["expiry_date"] = datetime.fromtimestamp(expiry / 1000).strftime("%Y-%m-%d %H:%M")
            continue
        service["vless_link"] = generate_vless_link(service["client_id"], service["email"], sid)
        status = get_client_status(sid, service["email"])
        if status:
            for field in ("total_gb", "remaining_gb", "remaining_time_display", "expiry_date", "is_active"):
                service[field] = status[field]
            if status.get("subId"):
                service["subscription"] = generate_sub_link(status["subId"], sid)
            update_config_active_status(service["email"], uid, status["is_active"])
    return render_template("configs.html", configs=services)


@app.get("/configs/<int:config_id>")
@login_required
def service_detail(config_id):
    for service in db.get_user_configs_with_server(current_user_id()):
        if service["config_id"] == config_id:
            return web_menu.menu_page(action="status_" + service["email"])
    abort(404)


@app.route("/free-trial", methods=["POST"])
@login_required
def free_trial():
    return web_menu.menu_page(action="buy_service_gift")


@app.route("/buy", methods=["GET", "POST"])
@login_required
def buy_service():
    return web_menu.menu_page(action="buy_service")


@app.route("/extend", methods=["POST"])
@login_required
def extend_config_request():
    return redirect(url_for("configs_view"))


@app.route("/support", methods=["GET", "POST"])
@login_required
def support():
    user_id = current_user_id()

    if request.method == "POST":
        subject = request.form.get("subject", "").strip()
        if not subject:
            flash("Ticket subject is required.", "error")
            return redirect(url_for("support"))

        ticket_id = create_ticket(user_id, subject)
        add_ticket_message(ticket_id, user_id, subject, False)
        flash(f"Ticket #{ticket_id} created.", "success")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))

    tickets = get_user_tickets(user_id)
    return render_template("support.html", tickets=tickets)


@app.route("/support/<int:ticket_id>", methods=["GET", "POST"])
@login_required
def ticket_detail(ticket_id):
    user_id = current_user_id()

    data = get_ticket_conversation(ticket_id, user_id, ADMIN_IDS)
    if not data.get("access"):
        flash("Access denied.", "error")
        return redirect(url_for("support"))

    if request.method == "POST":
        action = request.form.get("action", "reply")

        if action == "close":
            has_access, _owner = verify_ticket_access(ticket_id, user_id, ADMIN_IDS)
            if not has_access:
                flash("Access denied.", "error")
                return redirect(url_for("support"))

            close_ticket(ticket_id)
            flash("Ticket closed.", "success")
            return redirect(url_for("ticket_detail", ticket_id=ticket_id))

        reply_text = request.form.get("message", "").strip()
        if not reply_text:
            flash("Reply cannot be empty.", "error")
            return redirect(url_for("ticket_detail", ticket_id=ticket_id))

        is_admin_sender = user_id in ADMIN_IDS
        add_ticket_message(ticket_id, user_id, reply_text, is_admin_sender)
        update_ticket_status(ticket_id, "answered" if is_admin_sender else "open")
        flash("Reply sent.", "success")
        return redirect(url_for("ticket_detail", ticket_id=ticket_id))

    return render_template(
        "ticket_detail.html",
        ticket_id=ticket_id,
        ticket_data=data,
        is_admin_user=is_admin(),
    )


@app.route("/admin")
@login_required
@admin_required
def admin_dashboard():
    return web_menu.menu_page(admin=True)


@app.route("/admin/tools")
@login_required
@admin_required
def admin_tools():
    invite_codes = list_invite_codes()
    return render_template("admin_dashboard.html", invite_codes=invite_codes)


@app.route("/admin/settings", methods=["POST"])
@login_required
@admin_required
def admin_update_settings():
    max_config_gb_raw = request.form.get("max_config_gb", "").strip()
    global_expiry_date = request.form.get("global_expiry_date", "").strip()

    if max_config_gb_raw:
        try:
            max_config_gb = float(max_config_gb_raw)
            if max_config_gb < 0:
                raise ValueError
        except ValueError:
            flash("Max GB must be a non-negative number.", "error")
            return redirect(url_for("admin_dashboard"))
    else:
        max_config_gb = 0

    if not global_expiry_date:
        flash("Global expiry date is required.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        datetime.strptime(global_expiry_date, "%Y-%m-%d")
    except ValueError:
        flash("Global expiry date must be in YYYY-MM-DD format.", "error")
        return redirect(url_for("admin_dashboard"))

    update_app_settings(max_config_gb=max_config_gb, global_expiry_date=global_expiry_date)
    flash("Service policy updated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/invite-codes/create", methods=["POST"])
@login_required
@admin_required
def admin_create_invite_code():
    code_length_raw = request.form.get("code_length", "10").strip()
    if not code_length_raw.isdigit():
        flash("Invalid invite code length.", "error")
        return redirect(url_for("admin_tools"))

    code_length = max(6, min(int(code_length_raw), 32))
    alphabet = string.ascii_uppercase + string.digits
    code = "".join(secrets.choice(alphabet) for _ in range(code_length))

    try:
        create_invite_code(code, current_user_id())
        flash(f"Invite code created: {code}", "success")
    except sqlite3.IntegrityError:
        flash("Generated a duplicate invite code. Try again.", "error")

    return redirect(url_for("admin_tools"))


@app.route("/admin/plans", methods=["POST"])
@login_required
@admin_required
def admin_save_plan():
    name = request.form.get("name", "").strip()
    gb_raw = request.form.get("gb", "").strip()
    price_raw = request.form.get("price", "").strip()
    plan_key = request.form.get("plan_key", "").strip() or None
    is_active = request.form.get("is_active", "on") in ("on", "1", "true", "True")
    sort_order_raw = request.form.get("sort_order", "").strip()

    if not name or not gb_raw or not price_raw:
        flash("Name, GB and price are required for a plan.", "error")
        return redirect(url_for("admin_dashboard"))

    try:
        gb = float(gb_raw)
        price = float(price_raw)
    except ValueError:
        flash("GB and price must be numeric.", "error")
        return redirect(url_for("admin_dashboard"))

    sort_order = int(sort_order_raw) if sort_order_raw.isdigit() else None
    plan_key = save_vpn_plan(name, gb, price, plan_key=plan_key, is_active=is_active, sort_order=sort_order)
    flash(f"Plan {plan_key} saved.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/plans/<plan_key>/delete", methods=["POST"])
@login_required
@admin_required
def admin_delete_plan(plan_key):
    deleted = delete_vpn_plan(plan_key)
    if deleted:
        flash(f"Plan {plan_key} deleted.", "success")
    else:
        flash(f"Plan {plan_key} not found.", "error")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/pending")
@login_required
@admin_required
def admin_pending():
    pending = get_pending_payments()
    return render_template("admin_pending.html", pending=pending)


@app.route("/admin/pending/<int:payment_id>/approve", methods=["POST"])
@login_required
@admin_required
def approve_payment_web(payment_id):
    payment_record = get_payment_record(payment_id)
    if not payment_record or payment_record["status"] != "pending":
        flash("Payment not found or already processed.", "error")
        return redirect(url_for("admin_pending"))

    user_id = payment_record["user_id"]
    plan_name = payment_record["plan"]
    username = payment_record["username"]
    payment_type = payment_record["payment_type"] or "service"
    if payment_type == "gift":
        flash("Complete manual gifts in the Telegram admin panel.", "error")
        return redirect(url_for("admin_pending"))
    payment_amount = float(payment_record["amount"] or 0)
    plan_gb = float(payment_record["plan_gb"] or _parse_plan_gb(plan_name))
    policy = get_service_policy()

    if payment_type == "wallet_topup":
        success, new_balance = adjust_wallet_balance(user_id, payment_amount)
        if not success:
            flash("Unable to charge wallet.", "error")
            return redirect(url_for("admin_pending"))

        update_payment_status(payment_id, "approved")
        flash(
            f"Wallet top-up approved for user {user_id}. New balance: {new_balance:g}",
            "success",
        )
        return redirect(url_for("admin_pending"))

    is_extension = payment_type == "extension"
    extension_email = payment_record["target_email"]
    extension_client_id = payment_record["target_client_id"]

    try:
        if plan_gb <= 0:
            raise RuntimeError("Missing service quota")
        server_id = payment_record["server_id"]
        if payment_type == "web" and (payment_record["receipt_file_id"] or "").startswith("EXT::"):
            _, extension_email, extension_client_id, _ = payment_record["receipt_file_id"].split("::", 3)
            is_extension = True
        if is_extension and (not extension_email or not extension_client_id):
            raise RuntimeError("Stored extension details are incomplete")

        if is_extension:
            config_row = get_config_by_client_id(extension_client_id)
            if not config_row or config_row["user_id"] != user_id or config_row["email"] != extension_email:
                raise RuntimeError("Extension target does not belong to this user")
            server_id = config_row["server_id"] or server_id or default_server_id()
            status = get_client_status(server_id, extension_email)
            if not status:
                raise RuntimeError("Could not find client information")

            if policy['max_config_gb'] > 0 and status['total_gb'] + plan_gb > policy['max_config_gb']:
                raise RuntimeError(f"Extension exceeds the configured limit of {policy['max_config_gb']} GB")

            expiry_time = plan_expiry_ms(payment_record["expiry_rule"], policy,
                                         current_expiry_ms=status["expiry_time_ms"])
            success, error_msg = extend_client(server_id, extension_email, extension_client_id, plan_gb, expiry_time)
            if not success:
                raise RuntimeError(error_msg or "Failed to extend client")

            update_config_total_gb(extension_email, user_id, plan_gb)
            update_payment_status(payment_id, "approved")
            flash(f"Extension approved for {extension_email}.", "success")
        else:
            if policy['max_config_gb'] > 0 and plan_gb > policy['max_config_gb']:
                raise RuntimeError(f"Plan exceeds the configured limit of {policy['max_config_gb']} GB")

            suffix = random_suffix()
            user_identifier = username if username else str(user_id)
            email = f"{user_identifier}_{suffix}@vpn"
            if len(email) > 50:
                email = f"u{user_id}_{suffix}@vpn"

            total_bytes = int(round(plan_gb * (1024 ** 3)))
            server_id = server_id or default_server_id()
            expiry_time = plan_expiry_ms(payment_record["expiry_rule"], policy)

            client_id, error = create_client(server_id, email, total_bytes, expiry_time)
            if error:
                raise RuntimeError(error)

            save_new_config(user_id, email, client_id, plan_gb, server_id)
            referral_applied, referrer_user_id, commission_amount = credit_referral_bonus_if_first_service_purchase(user_id, payment_amount)
            update_payment_status(payment_id, "approved")
            flash(f"Payment #{payment_id} approved and config created.", "success")

            if referral_applied and referrer_user_id:
                flash(
                    f"Referral bonus {commission_amount:g} credited to user {referrer_user_id}.",
                    "success",
                )

    except Exception as exc:
        logger.exception("Error approving payment")
        flash(f"Error approving payment: {exc}", "error")

    return redirect(url_for("admin_pending"))


@app.route("/admin/pending/<int:payment_id>/reject", methods=["POST"])
@login_required
@admin_required
def reject_payment_web(payment_id):
    payment_record = get_payment_record(payment_id)
    if not payment_record or payment_record["status"] != "pending":
        flash("Payment not found or already processed.", "error")
        return redirect(url_for("admin_pending"))

    if payment_record["payment_type"] == "gift":
        if not reject_gift_request(payment_id):
            flash("Payment not found or already processed.", "error")
            return redirect(url_for("admin_pending"))
    else:
        update_payment_status(payment_id, "rejected")
    flash(f"Payment #{payment_id} rejected.", "success")
    return redirect(url_for("admin_pending"))


@app.route("/admin/users")
@login_required
@admin_required
def admin_users():
    conn = _db_connection()
    users = conn.execute(
        """
        SELECT u.user_id, u.first_name, u.username, COUNT(c.config_id) AS config_count, MAX(c.created_at) AS last_created
        FROM users u
        LEFT JOIN configs c ON u.user_id = c.user_id
        GROUP BY u.user_id
        ORDER BY last_created DESC
        LIMIT 100
        """
    ).fetchall()
    conn.close()
    return render_template("admin_users.html", users=users)


@app.route("/admin/tickets")
@login_required
@admin_required
def admin_tickets():
    conn = _db_connection()
    tickets = conn.execute(
        """
        SELECT t.ticket_id, t.subject, t.status, u.first_name, u.username
        FROM tickets t
        JOIN users u ON t.user_id = u.user_id
        ORDER BY
            CASE
                WHEN t.status = 'open' THEN 1
                WHEN t.status = 'answered' THEN 2
                ELSE 3
            END,
            t.created_at DESC
        LIMIT 100
        """
    ).fetchall()
    conn.close()
    return render_template("admin_tickets.html", tickets=tickets)


@app.route("/admin/clients")
@login_required
@admin_required
def admin_clients():
    xui_clients = get_all_clients_multi_server() or []
    db_clients = get_all_db_configs() or []

    merged = {}
    for client in xui_clients:
        cid = client.get("id")
        if not cid:
            continue
        merged[cid] = {
            "client_id": cid,
            "email": client.get("email"),
            "remaining_gb": client.get("remaining_gb", "-"),
            "total_gb": client.get("total_gb", "-"),
            "expiry_date": client.get("expiry_date", "Unknown"),
            "remaining_time_display": client.get("remaining_time_display", "Unknown"),
            "is_active": client.get("is_active", client.get("enable", False)),
            "source": "xui",
        }

    for db_client in db_clients:
        cid = db_client.get("client_id")
        if not cid:
            continue
        if cid in merged:
            merged[cid].update(
                {
                    "user_id": db_client.get("user_id"),
                    "username": db_client.get("username"),
                    "first_name": db_client.get("first_name"),
                    "source": "both",
                }
            )
        else:
            merged[cid] = {
                "client_id": cid,
                "email": db_client.get("email"),
                "remaining_gb": "-",
                "total_gb": db_client.get("total_gb"),
                "expiry_date": "Unknown",
                "remaining_time_display": "Unknown",
                "is_active": bool(db_client.get("is_active")),
                "user_id": db_client.get("user_id"),
                "username": db_client.get("username"),
                "first_name": db_client.get("first_name"),
                "source": "db",
            }

    clients = sorted(list(merged.values()), key=lambda item: item.get("email") or "")
    return render_template("admin_clients.html", clients=clients)


@app.route("/admin/clients/<client_id>/delete", methods=["POST"])
@login_required
@admin_required
def admin_delete_client(client_id):
    row = get_config_by_client_id(client_id)
    server_id = row and row["server_id"]
    if not server_id:
        matches = [c["server_id"] for c in get_all_clients_multi_server() if c.get("id") == client_id]
        if len(matches) != 1:
            flash("Cannot identify a unique panel client.", "error")
            return redirect(url_for("admin_clients"))
        server_id = matches[0]
    xui_ok, xui_error = delete_client(server_id, client_id)
    db_ok = xui_ok and delete_config_by_client_id(client_id)

    if xui_ok:
        message = f"Client {client_id[:8]}... deleted from XUI"
        if db_ok:
            message += " and database."
        else:
            message += ", but database cleanup failed."
        flash(message, "success")
    else:
        flash(f"Failed to delete from XUI: {xui_error}", "error")

    return redirect(url_for("admin_clients"))


@app.route("/admin/extend-all", methods=["POST"])
@login_required
@admin_required
def admin_extend_all():
    days_raw = request.form.get("days", "")
    if not days_raw.isdigit():
        flash("Invalid day count.", "error")
        return redirect(url_for("admin_dashboard"))

    days = int(days_raw)
    configs = get_all_configs_with_users()
    updated = 0

    for conf in configs:
        email = conf["email"]
        client_id = conf["client_id"]
        user_id = conf["user_id"]
        server_id = conf["server_id"] or default_server_id()
        status = get_client_status(server_id, email)
        if not status:
            continue
        expiry = max(int(time.time() * 1000), status["expiry_time_ms"]) + days * 86400000
        success, _error = extend_client(server_id, email, client_id, 0, expiry)
        db_ok = success and update_config_total_gb(email, user_id, 0)
        if success and db_ok:
            updated += 1

    flash(f"Extended {updated} clients by {days} days.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/toggle-buy", methods=["POST"])
@login_required
@admin_required
def admin_toggle_buy():
    enabled = request.form.get("enabled", "no") == "yes"
    db.set_sales_enabled(enabled)
    flash(f"Buying is now {'enabled' if enabled else 'disabled' }.", "success")
    return redirect(url_for("admin_dashboard"))


if __name__ == "__main__":
    init_db()
    from web_server import tls_files
    app.run(host="0.0.0.0", port=5500, ssl_context=tls_files())
