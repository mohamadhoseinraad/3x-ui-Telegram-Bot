"""Render the bot's keyboards and run their handlers in a private web session."""
import asyncio
import base64
import html
import re
import secrets
import threading
import time
from collections import OrderedDict
from types import SimpleNamespace
from urllib.parse import urlsplit

from flask import abort, current_app, flash, redirect, render_template, request, session, url_for
from telegram import Bot
from telegram.request import HTTPXRequest

import bot
import config
import database as db
import menus
from translations import TRANSLATIONS, translate


# Keep prompt data, credentials and receipt links out of signed client cookies.
# The web server runs one threaded worker. Restarting it expires open prompts.
_lock = threading.Lock()
_screens = OrderedDict()
_codes = {}


def tr(key):
    return translate(key, session.get("lang", "fa"))


def telegram():
    return Bot(config.BOT_TOKEN, request=HTTPXRequest(proxy=config.TELEGRAM_PROXY_URL or None))


async def send_code(uid, code):
    async with telegram() as client:
        await client.send_message(chat_id=uid, text=f"کد اتصال حساب وب: {code}\nاین کد را در اختیار دیگران نگذارید.")


def verify_link(uid, code):
    now = time.monotonic()
    key = (session["csrf"], uid)
    with _lock:
        for old in list(_codes):
            if now - _codes[old][0] > 300:
                del _codes[old]
        if code:
            entry = _codes.get(key)
            if not entry or not code.isascii() or not secrets.compare_digest(entry[1], code):
                if entry:
                    entry[2] -= 1
                    if not entry[2]:
                        del _codes[key]
                flash(tr("code_invalid"), "error")
                return False
            del _codes[key]
            return True
        if any(k[1] == uid and now - v[0] < 60 for k, v in _codes.items()):
            flash(tr("code_wait"), "error")
            return False
        code = f"{secrets.randbelow(100000000):08d}"
        _codes[key] = [now, code, 5]
    try:
        asyncio.run(send_code(uid, code))
    except Exception:
        with _lock:
            _codes.pop(key, None)
        flash(tr("code_failed"), "error")
        return False
    session["link_target"] = uid
    flash(tr("code_sent"), "success")
    return False


def plain_text(text, mode):
    if mode == "HTML":
        return html.unescape(re.sub(r"</?(?:b|i|u|s|pre|code|strong|em)>", "", text))
    if mode == "Markdown":
        return re.sub(r"([*`])([^\n]+?)\1", r"\2", text)
    return text


def keyboard(markup):
    rows = []
    for row in markup.inline_keyboard if markup else ():
        choices = []
        for button in row:
            if button.callback_data:
                label = button.text
                if session.get("lang") == "en":
                    label = TRANSLATIONS["en"].get("menu_" + button.callback_data, label)
                choices.append((label, button.callback_data, None))
            elif button.url and urlsplit(button.url).scheme == "https":
                choices.append((button.text, None, button.url))
        if choices:
            rows.append(choices)
    return rows


class Screen:
    def __init__(self, uid, admin=False):
        self.uid = uid
        self.admin = admin
        self.state = {}
        self.text = ""
        self.photo = None
        self.notice = ""
        self.rows = keyboard(menus.get_admin_menu_keyboard() if admin else menus.get_main_menu_keyboard())

    @property
    def receipt(self):
        return self.state.get("awaiting_wallet_topup_receipt") or self.state.get("awaiting_direct_receipt")

    @property
    def prompt(self):
        return any(v and (k.startswith("awaiting_") or k in {
            "plan_form", "assign_client_id", "creating_ticket", "replying_to"
        }) for k, v in self.state.items())

    def save(self):
        self.nonce = secrets.token_urlsafe(24)
        self.created = time.monotonic()
        with _lock:
            _screens[session["csrf"]] = self
            _screens.move_to_end(session["csrf"])
            while _screens and (len(_screens) > 512 or self.created - next(iter(_screens.values())).created > 1800):
                _screens.popitem(last=False)


class BrowserChat:
    """Capture private replies locally. Other recipients still receive Telegram notifications."""
    username = config.BOT_ID

    def __init__(self, screen):
        self.screen = screen
        self.client = None
        self.message = SimpleNamespace(
            chat_id=screen.uid, message_id=1, text=screen.text, chat=SimpleNamespace(type="private"),
            reply_text=self.reply, edit_text=self.reply, photo=[],
        )

    async def remote(self):
        if self.client is None:
            self.client = telegram()
            await self.client.initialize()
        return self.client

    async def reply(self, text, reply_markup=None, parse_mode=None, **kwargs):
        self.screen.text = plain_text(text, parse_mode)
        self.screen.rows = keyboard(reply_markup)
        return self.message

    async def answer(self, text=None, **kwargs):
        if text:
            flash(text)

    async def send_message(self, chat_id, text, **kwargs):
        if chat_id == self.screen.uid:
            return await self.reply(text, **kwargs)
        if int(chat_id) < 0:
            raise ValueError("Web-only user has no Telegram inbox")
        return await (await self.remote()).send_message(chat_id=chat_id, text=text, **kwargs)

    async def send_photo(self, chat_id, photo, caption="", **kwargs):
        client = await self.remote()
        if chat_id != self.screen.uid:
            return await client.send_photo(chat_id=chat_id, photo=photo, caption=caption, **kwargs)
        file = await client.get_file(photo)
        self.screen.photo = base64.b64encode(await file.download_as_bytearray()).decode("ascii")
        return await self.reply(caption, **kwargs)

    async def dispatch(self, action, text, image):
        screen = self.screen
        profile = db.get_user_by_id(screen.uid) or {}
        name = profile.get("first_name") or session.get("username", "")
        user = SimpleNamespace(id=screen.uid, username=profile.get("username"), first_name=name,
                               last_name=profile.get("last_name"), full_name=name)
        query = SimpleNamespace(data=action, from_user=user, message=self.message,
                                answer=self.answer, edit_message_text=self.reply)
        update = SimpleNamespace(callback_query=query, effective_user=user, message=self.message,
                                 effective_chat=self.message.chat)
        context = SimpleNamespace(user_data=screen.state, bot=self, bot_data={}, args=[])
        screen.photo = None
        screen.notice = ""
        if action and screen.prompt and action != "cancel_payment" and not action.startswith("admin_assign_pick_"):
            for key in list(screen.state):
                if key.startswith("awaiting_") or key in ("creating_ticket", "replying_to", "assign_client_id", "plan_form"):
                    screen.state.pop(key)
        if action in ("back_to_main", "admin_menu", "wallet_menu", "support", "admin_manage_clients"):
            screen.state.clear()
        if action == "admin_menu":
            screen.admin = True
        elif action == "back_to_main":
            screen.admin = False
        try:
            if action:
                previous = screen.text, screen.rows
                await bot.dispatch_callback(update, context)
                if action.startswith("atlas_check_") and not screen.rows:
                    screen.notice = screen.text
                    screen.text, screen.rows = previous
            elif image:
                # The payment schema stores Telegram file IDs. Upload only to the verified owner.
                sent = await (await self.remote()).send_photo(chat_id=screen.uid, photo=image)
                self.message.photo = sent.photo
                await bot.handle_receipt(update, context)
            else:
                self.message.text = text
                await bot.dispatch_text(update, context)
        finally:
            if self.client:
                await self.client.shutdown()


def menu_page(admin=False, action=None):
    screen = Screen(session["user_id"], admin)
    if action:
        asyncio.run(BrowserChat(screen).dispatch(action, "", None))
    screen.save()
    return render_template("menu.html", screen=screen, balance=db.get_wallet_balance(screen.uid))


def interact():
    uid = session["user_id"]
    key = session["csrf"]
    with _lock:
        screen = _screens.get(key)
        if not screen or screen.uid != uid or time.monotonic() - screen.created > 1800:
            return redirect(url_for("dashboard"))
        if screen.admin and uid not in config.ADMIN_IDS:
            abort(403)
        if request.method == "POST":
            if request.form.get("nonce") != screen.nonce:
                abort(409)
            action = request.form.get("action")
            if action and action not in {a for row in screen.rows for _, a, _ in row if a}:
                abort(403)
            if not action and not screen.prompt:
                abort(400)
            del _screens[key]  # consume before any network call, including double clicks
    if request.method == "GET":
        return render_template("menu.html", screen=screen, balance=db.get_wallet_balance(uid))
    image = request.files.get("receipt")
    text = request.form.get("text", "").strip()
    if image and (not screen.receipt or action or image.mimetype not in ("image/jpeg", "image/png")):
        abort(400)
    if not action and screen.state.get("awaiting_broadcast") and not request.form.get("confirm"):
        abort(400)
    if not action and not image and not 0 < len(text) <= 4096:
        flash(tr("input_required"), "error")
    elif uid < 0 and (image or action in ("pay_atlas", "atlas_topup", "referral_info")
                      or (action and action.startswith(("gift_", "pay_")) and
                          (db.get_server(screen.state.get("selected_server_id")) or {}).get("type") == "manual")):
        flash(tr("link_first"), "error")
    else:
        try:
            asyncio.run(BrowserChat(screen).dispatch(action, text, image.read() if image else None))
        except Exception as exc:
            # Never include API requests, private messages or credentials in logs.
            current_app.logger.warning("Web menu failed (%s)", type(exc).__name__)
            flash(tr("menu_error"), "error")
            return redirect(url_for("admin_dashboard" if screen.admin else "dashboard"))
    screen.save()
    return redirect(url_for("web_interact"))
