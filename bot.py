"""
VPN Telegram Bot
A bot for managing VPN services through Telegram
"""
import logging
import asyncio
import atlaspay
import config
import database as db
import math
import random
import re
import string
import time
import uuid
from datetime import datetime

from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    CallbackQueryHandler,
    ContextTypes,
    MessageHandler,
    filters
)
from telegram import MenuButtonCommands, MenuButtonWebApp, WebAppInfo


from client_management import (
    show_all_clients,
    confirm_delete_client,
    delete_client_handler,
    cancel_delete_client,
    start_assign_client,
    handle_assign_client_message,
    pick_assign_user,
)
from config import BOT_TOKEN, TELEGRAM_PROXY_URL, ADMIN_IDS, BOT_ID, DB_FILE, MINI_APP_URL, ALLOW_BUY, get_payment_msg
from database import (
    init_db, get_or_create_user, get_user_configs, save_new_config,
    update_config_active_status, get_client_id_by_email,
    save_payment_request, get_all_users, get_wallet_balance, adjust_wallet_balance,
    create_ticket, add_ticket_message, close_ticket, update_ticket_status, verify_ticket_access,
    get_formatted_user_tickets, get_ticket_conversation, get_payment_record, update_payment_status,
    get_pending_payments, update_config_total_gb, get_all_configs_with_users,
    get_service_policy, update_app_settings,
    get_user_referral_state, credit_referral_bonus_if_first_service_purchase,
    get_all_servers, get_server, get_active_servers, save_server, delete_server,
    toggle_server_active, get_server_for_config, get_user_configs_with_server,
    add_payment_card, get_all_payment_cards, toggle_payment_card, delete_payment_card
)
from database import (
    get_vpn_plans, save_vpn_plan, delete_vpn_plan,
    reserve_gift_claim, release_gift_claim, set_server_plan_active, update_vpn_plan, update_plan_active,
    get_manual_config_expiry, fulfill_manual_payment, reject_gift_request,
)
from menus import (
    build_vpn_plans, get_main_menu_keyboard, get_free_trial_keyboard, get_vpn_plans_keyboard,
    get_back_to_main_button, get_configs_keyboard, get_config_status_keyboard,
    get_admin_approval_keyboard, get_support_keyboard, get_admin_menu_keyboard, get_vpn_extend_plans_keyboard,
    get_buy_allow_keyboard, get_extend_all_client_day, get_wallet_keyboard, get_payment_method_keyboard, telegram_payment_cards,
    get_server_selection_keyboard, get_admin_servers_keyboard, get_admin_server_actions_keyboard,
    get_admin_server_fields_keyboard, get_admin_extend_server_keyboard,
    get_admin_cards_keyboard, get_admin_card_actions_keyboard
)
from xui_api import (ClientCreationUncertain, get_client_status, create_client, extend_client,
    get_all_clients_multi_server, _legacy_delete_client, login_to_xui, uses_proxy, uses_local_dns)
from notification_service import start_notification_service
from service_links import generate_sub_link, generate_vless_link
from plan_expiry import parse_plan_expiry, plan_expiry_label, plan_expiry_ms

# Configure logging
logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
# HTTPX request URLs can contain the Telegram bot token.
logging.getLogger("httpx").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

def _resolve_server_id(context, user_id):
    """
    Determine which server to use for a pending action.
    Priority:
      1. context.user_data['selected_server_id']
      2. First active server from DB
    """
    sid = context.user_data.get('selected_server_id')
    if sid:
        server = get_server(sid)
        return sid if server and server['is_active'] else None
    servers = get_active_servers()
    if servers:
        return servers[0][0]
    return None

def random_suffix(length=6):
    """Generate a random suffix for email addresses"""
    return ''.join(random.choices(string.ascii_lowercase + string.digits, k=length))

def _parse_plan_gb(plan_name):
    """Extract the plan size in GB from a plan name."""
    import re

    if plan_name is None:
        return 0.0

    if isinstance(plan_name, (int, float)):
        return float(plan_name)

    text = str(plan_name)
    if not text:
        return 0.0

    persian_digits = str.maketrans("۰۱۲۳۴۵۶۷۸۹", "0123456789")
    arabic_digits = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    text = text.translate(persian_digits).translate(arabic_digits)

    match = re.search(r'(\d+(?:[.,]\d+)?)\s*(?:گیگابایت|گیگاب|گیگ|GB|G)\b', text, re.IGNORECASE)
    if match:
        return float(match.group(1).replace(',', '.'))

    match = re.search(r'(\d+(?:[.,]\d+)?)', text)
    if match:
        return float(match.group(1).replace(',', '.'))

    return 0.0


def _format_wallet_amount(amount):
    """Format a wallet balance or charge amount for display."""
    try:
        numeric_amount = float(amount)
    except (TypeError, ValueError):
        return str(amount)

    if numeric_amount.is_integer():
        return str(int(numeric_amount))

    return f"{numeric_amount:g}"


def _format_price_toman(amount):
    """Format numeric amount with thousands separators and append 'تومن'."""
    try:
        n = float(amount)
    except Exception:
        return str(amount) + " تومن"

    if n.is_integer():
        s = f"{int(n):,}"
    else:
        s = f"{n:,.2f}".rstrip('0').rstrip('.')
    return f"{s} تومن"


def _build_referral_link(user_id, bot_username=None):
    bot_username = (bot_username or BOT_ID or "").lstrip("@")
    if bot_username:
        return f"https://t.me/{bot_username}?start=ref_{user_id}"
    return "لینک دعوت در دسترس نیست؛ نام ربات تنظیم نشده است."


def _parse_referrer_arg(args):
    if not args:
        return None

    raw_value = args[0].strip()
    if not raw_value:
        return None

    if raw_value.startswith("ref_"):
        raw_value = raw_value[4:]
    elif raw_value.startswith("ref="):
        raw_value = raw_value[4:]

    if not raw_value.isdigit():
        return None

    referrer_user_id = int(raw_value)
    return referrer_user_id if referrer_user_id > 0 else None


def _build_order(kind, label, gb, amount, back_callback, email=None, client_id=None,
                 plan_key=None, server_id=None, expiry_rule=None):
    """Store the pending purchase or extension request in user_data."""
    return {
        'kind': kind,
        'label': label,
        'gb': float(gb) if gb is not None else 0,
        'amount': float(amount),
        'back_callback': back_callback,
        'email': email,
        'client_id': client_id,
        'plan_key': plan_key,
        'server_id': server_id,
        'expiry_rule': expiry_rule,
    }


def _clear_payment_context(context: ContextTypes.DEFAULT_TYPE):
    """Remove temporary payment-related state from user data."""
    for key in (
        'pending_order',
        'receipt_message',
        'awaiting_direct_receipt',
        'awaiting_atlas_amount',
        'awaiting_wallet_topup_amount',
        'awaiting_wallet_topup_receipt',
        'wallet_topup_amount',
    ):
        context.user_data.pop(key, None)


async def _send_payment_notification(context: ContextTypes.DEFAULT_TYPE, payment_id, user, order, receipt_file_id, payment_type):
    """Notify admins about a new payment request."""
    extension_info = ''
    if order.get('kind') == 'extension' and order.get('email'):
        extension_info = f"\nتمدید برای: {order['email']}"

    amount_text = _format_wallet_amount(order.get('amount', 0))
    gb_text = _format_wallet_amount(order.get('gb', 0))
    payment_label = 'شارژ کیف پول' if payment_type == 'wallet_topup' else 'پرداخت سرویس'
    if payment_type == 'gift':
        payment_label = 'هدیه سرور دستی'
    expiry_info = f"\nاعتبار: {plan_expiry_label(order['expiry_rule'])}" if order.get('expiry_rule') else ''

    caption = (
        f"درخواست {payment_label}:\n"
        f"کاربر: {user.full_name}\n"
        f"پلن: {order['label']}\n"
        f"حجم: {gb_text} گیگ\n"
        f"مبلغ: {_format_price_toman(order.get('amount', 0))}"
        f"{extension_info}{expiry_info}\n"
        f"شناسه پرداخت: {payment_id}"
    )

    for admin_id in ADMIN_IDS:
        try:
            if receipt_file_id and receipt_file_id.startswith("text:"):
                text_content = receipt_file_id[5:]
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=f"{caption}\n\nمتن رسید/شماره پیگیری:\n{text_content}",
                    reply_markup=get_admin_approval_keyboard(payment_id)
                )
            else:
                await context.bot.send_photo(
                    chat_id=admin_id,
                    photo=receipt_file_id,
                    caption=caption,
                    reply_markup=get_admin_approval_keyboard(payment_id)
                )
        except Exception as exc:
            logger.error(f"Error notifying admin {admin_id}: {exc}")


async def _fulfill_order_with_wallet(query, user_id, context, order):
    """Create or extend a service immediately using wallet balance."""
    balance = get_wallet_balance(user_id)
    cost = float(order['amount'])

    if balance < cost:
        await query.edit_message_text(
            f"موجودی کیف پول شما کافی نیست.\n\n"
            f"موجودی فعلی: {_format_wallet_amount(balance)}\n"
            f"مبلغ مورد نیاز: {_format_wallet_amount(cost)}",
            reply_markup=get_payment_method_keyboard(order['back_callback'], cost, insufficient=True)
        )
        return False

    policy = get_service_policy()
    server_id = order.get('server_id') or _resolve_server_id(context, user_id)
    if not server_id:
        await query.edit_message_text(
            "⚠️ سروری انتخاب نشده است.",
            reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
        )
        return False

    try:
        srv = get_server(server_id)
        if not srv or not srv['is_active']:
            raise ValueError("این سرور غیرفعال است.")
        expiry_rule = order.get('expiry_rule')
        expiry_time = plan_expiry_ms(expiry_rule, policy)
        is_manual = srv and srv.get('type') == 'manual'

        # IF SERVER IS MANUAL: Queue the order instead of instant generation
        if is_manual:
            adjust_wallet_balance(user_id, -cost)
            payment_id = save_payment_request(
                user_id, order['label'], "text:پرداخت از کیف پول",
                payment_type=order['kind'], amount=cost,
                target_email=order.get('email'), target_client_id=order.get('client_id'),
                plan_key=order.get('plan_key'), plan_gb=order.get('gb'), server_id=server_id,
                expiry_rule=expiry_rule,
            )
            await _send_payment_notification(context, payment_id, query.from_user, order, "text:پرداخت از کیف پول",
                                             order['kind'])

            await query.edit_message_text(
                f"✅ مبلغ {_format_wallet_amount(cost)} از کیف پول شما کسر شد.\n\n"
                "از آنجا که این سرور از نوع **دستی (Manual)** است، درخواست شما برای پشتیبانی ارسال شد و پس از بررسی، لینک کانفیگ ارسال خواهد شد.",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
            )
            return True
        if order['kind'] == 'extension':
            email = order['email']
            client_id = order['client_id']
            plan_gb = float(order['gb'])
            status = get_client_status(server_id, email)
            if not status:
                raise Exception("خطا در دریافت اطلاعات سرویس فعلی")

            if policy['max_config_gb'] > 0 and status['total_gb'] + plan_gb > policy['max_config_gb']:
                raise Exception(f"تمدید از محدودیت {policy['max_config_gb']} گیگابایت بیشتر می‌شود")

            expiry_time = plan_expiry_ms(expiry_rule, policy, current_expiry_ms=status.get('expiry_time_ms') or 0)
            success, error_msg = extend_client(server_id, email, client_id, plan_gb, expiry_time)
            if not success:
                raise Exception(f"خطا در تمدید سرویس: {error_msg}")

            if not update_config_total_gb(email, user_id, plan_gb):
                logger.warning(f"Failed to update database for wallet extension {email}")

            vless_link = generate_vless_link(client_id, email, server_id)
            sub_link = generate_sub_link(status['subId'], server_id)
            adjust_wallet_balance(user_id, -cost)
            await query.edit_message_text(
                f"✅ تمدید شما با کیف پول انجام شد.\n\n"
                f"مبلغ کسر شده: {_format_wallet_amount(cost)}\n"
                f"موجودی باقی‌مانده: {_format_wallet_amount(get_wallet_balance(user_id))}\n\n"
                f"🔗 لینک کانفیگ شما:\n`{vless_link}`"
                f"🔗 لینک سابسکریپشن :\n {sub_link}",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
            )
            return True
        else:
            plan_gb = float(order['gb'])
            if policy['max_config_gb'] > 0 and plan_gb > policy['max_config_gb']:
                raise Exception(f"پلن از محدودیت {policy['max_config_gb']} گیگابایت بیشتر است")

            client_id = str(uuid.uuid4())
            suffix = random_suffix()
            user = query.from_user
            user_identifier = user.username if user.username else str(user_id)
            email = f"{user_identifier}_{suffix}@vpn"
            if len(email) > 50:
                email = f"u{user_id}_{suffix}@vpn"

            total_bytes = int(round(plan_gb * (1024 ** 3)))
            client_id, error = create_client(server_id, email, total_bytes, expiry_time)
            if error:
                raise Exception(f"خطا در ایجاد کانفیگ: {error}")

            save_new_config(user_id, email, client_id, plan_gb, server_id=server_id)
            referral_applied, referrer_user_id, commission_amount = credit_referral_bonus_if_first_service_purchase(user_id, cost)
            adjust_wallet_balance(user_id, -cost)
            vless_link = generate_vless_link(client_id, email, server_id)

            await query.edit_message_text(
                f"✅ پرداخت با کیف پول انجام شد!\n\n"
                f"مبلغ کسر شده: {_format_wallet_amount(cost)}\n"
                f"موجودی باقی‌مانده: {_format_wallet_amount(get_wallet_balance(user_id))}\n\n"
                f"🔗 لینک کانفیگ:\n`{vless_link}`",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
            )
            if referral_applied and referrer_user_id:
                try:
                    await context.bot.send_message(
                        chat_id=referrer_user_id,
                        text=(
                            f"🎉 یک عضو جدید با دعوت شما اولین خرید خود را انجام داد.\n"
                            f"{_format_price_toman(commission_amount)} به کیف پول شما اضافه شد."
                        )
                    )
                except Exception:
                    logger.exception("Failed to notify referrer %s", referrer_user_id)
            return True
    except Exception as exc:
        logger.error(f"Wallet payment error: {exc}")
        await query.edit_message_text(
            f"⚠️ خطا در پرداخت با کیف پول: {exc}",
            reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
        )
        return False

    return False

# Command handlers
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the /start command"""
    _clear_payment_context(context)
    user = update.effective_user
    referrer_user_id = _parse_referrer_arg(context.args)
    if referrer_user_id == user.id:
        referrer_user_id = None

    get_or_create_user(user.id, user.username, user.first_name, user.last_name, referrer_user_id=referrer_user_id)

    if update.effective_chat.type == "private" and context.args:
        if await handle_mini_app_start(update, context, context.args[0]):
            return

    welcome_message = (
        "گزینه مورد نظر را انتخاب کنید\n"
        "این سرویس به تازگی راه اندازی شده است و درحال حاضر صرفا جهت تست قرار داده شده.\n"
        "امیدوارم کیفیت لطفا نظرات خود را با ما در میان بگذارید."
    )
    if referrer_user_id:
        welcome_message += "\n\nدعوت شما ثبت شد و در اولین خرید این کاربر، پورسانت به کیف پول شما اضافه می‌شود."

    mini_app_url = MINI_APP_URL if update.effective_chat.type == "private" else ""
    await update.message.reply_text(welcome_message, reply_markup=get_main_menu_keyboard(mini_app_url))


async def handle_mini_app_start(update, context, action):
    """Resume a Mini App action in the chat without submitting an order."""
    commands = {"mini_wallet": wallet_command, "mini_support": support_command}
    if action in commands:
        await commands[action](update, context)
        return True

    if action == "mini_services":
        configs = get_user_configs(update.effective_user.id)
        await update.message.reply_text(
            "لطفاً سرویس مورد نظر را انتخاب کنید:" if configs else "سرویسی برای شما یافت نشد.",
            reply_markup=get_configs_keyboard(configs),
        )
        return True

    match = re.fullmatch(r"mini_(offer|gift)_([0-9]{1,19})_([0-9]{1,19})", action)
    if not match:
        return False

    kind, ref, plan_id = match.groups()
    button_text = "مشاهده روش‌های پرداخت" if kind == "offer" else "درخواست هدیه"
    await update.message.reply_text(
        "برای ادامه، گزینه زیر را انتخاب کنید.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton(button_text, callback_data=f"mini_{kind}_{ref}_{plan_id}")],
            *get_back_to_main_button(),
        ]),
    )
    return True


async def handle_mini_app_plan(query, data, user_id, context):
    match = re.fullmatch(r"mini_(offer|gift)_([0-9]{1,19})_([0-9]{1,19})", data)
    if not match or query.message is None or query.message.chat.type != "private":
        return

    kind, ref, plan_id = match.groups()
    server = next((srv for srv in get_all_servers() if str(srv["server_ref"]) == ref), None)
    if server is None:
        await query.edit_message_text(
            "این سرور در دسترس نیست.",
            reply_markup=InlineKeyboardMarkup(get_back_to_main_button()),
        )
        return

    context.user_data["selected_server_id"] = server["server_id"]
    callback_data = f"{kind}_{ref}_{plan_id}"
    if kind == "offer":
        await handle_plan_selection(query, callback_data, user_id, context)
    else:
        await handle_free_trial(query, callback_data, user_id, context)


async def referral_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Show the user's referral link and commission info."""
    user = update.effective_user
    get_or_create_user(user.id, user.username, user.first_name, user.last_name)
    policy = get_service_policy()
    referral_percent = policy.get("referral_commission_percent", 20)
    referral_link = _build_referral_link(user.id, getattr(context.bot, "username", None))

    await update.message.reply_text(
        f"لینک دعوت شما:\n{referral_link}\n\n"
        f"پورسانت فعلی برای اولین خرید هر عضو جدید: {referral_percent:g}%",
        reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("بازگشت", callback_data="back_to_main")]])
    )

async def admin_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the /admin command"""
    user_id = update.effective_user.id
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("شما اجازه دسترسی به این بخش را ندارید.")
        return

    context.user_data.pop('plan_form', None)
    context.user_data.pop('awaiting_manual_config', None)
    await update.message.reply_text(
        "🔐 پنل مدیریت\n\nلطفا یک گزینه را انتخاب کنید:",
        reply_markup=get_admin_menu_keyboard()
    )

async def broadcast_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the /broadcast command"""
    user_id = update.effective_user.id
    if user_id not in ADMIN_IDS:
        await update.message.reply_text("دسترسی رد شد.")
        return

    if not context.args:
        await update.message.reply_text("لطفاً پیام خود را بعد از دستور /broadcast وارد کنید.")
        return

    message = ' '.join(context.args)
    users = get_all_users()

    success = 0
    failed = 0

    for user_id in users:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"📢 اطلاعیه:\n\n{message}"
            )
            success += 1
        except Exception as e:
            logger.error(f"Error sending broadcast to {user_id}: {e}")
            failed += 1

    await update.message.reply_text(
        f"پیام به {success} کاربر ارسال شد.\n"
        f"ارسال به {failed} کاربر ناموفق بود."
    )

async def support_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the /support command"""
    await update.message.reply_text(
        "🔧 بخش پشتیبانی\n\nلطفا یکی از گزینه ها را انتخاب کنید:",
        reply_markup=get_support_keyboard()
    )


async def wallet_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle the /wallet command"""
    user = update.effective_user
    get_or_create_user(user.id, user.username, user.first_name, user.last_name)

    balance = get_wallet_balance(user.id)
    await update.message.reply_text(
        f"💰 موجودی کیف پول شما: {_format_wallet_amount(balance)}\n\n"
        "برای شارژ کیف پول از دکمه زیر استفاده کنید.",
        reply_markup=get_wallet_keyboard()
    )

# Callback query handlers
async def callback_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle all callback queries"""
    query = update.callback_query
    await query.answer()

    data = query.data
    user_id = query.from_user.id

    if data == "pay_direct" and context.user_data.get("awaiting_direct_receipt"):
        return
    if data == "cancel_payment":
        if context.user_data.get("receipt_message") == (query.message.chat_id, query.message.message_id):
            _clear_payment_context(context)
            await show_main_menu(query)
        return

    if (context.user_data.get("awaiting_direct_receipt")
            or context.user_data.get("awaiting_wallet_topup_receipt")
            or context.user_data.get("awaiting_wallet_topup_amount")):
        _clear_payment_context(context)

    if data != "atlas_topup":
        context.user_data.pop("awaiting_atlas_amount", None)

    # Main menu options
    if data == "check_status":
        await handle_check_status(query, user_id)
        # In callback_handler:
    elif data == "buy_service":
        context.user_data.pop('selected_server_id', None)
        context.user_data['server_flow'] = 'buy'
        await handle_buy_service(query, user_id, context)
    elif data == "buy_service_gift":
        context.user_data.pop('selected_server_id', None)
        context.user_data['server_flow'] = 'gift'
        await handle_buy_service_gift(query, user_id, context)
    elif data == "atlas_topup" and atlaspay.enabled():
        _clear_payment_context(context)
        context.user_data["awaiting_atlas_amount"] = True
        await query.edit_message_text(
            "مبلغ شارژ با اطلس‌پی را به تومان وارد کنید (۵۰٬۰۰۰ تا ۲٬۰۰۰٬۰۰۰).",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("بازگشت", callback_data="wallet_menu")]]))
    elif data.startswith("atlas_check_"):
        value = data.removeprefix("atlas_check_")
        if value.isascii() and value.isdigit() and len(value) <= 18:
            await check_atlas_payment(int(value), context, user_id)
    elif data == "wallet_menu":
        await show_wallet_menu(query, user_id)
    elif data == "referral_info":
        await show_referral_info(query, user_id, context)
    elif data == "wallet_topup":
        await prompt_wallet_topup_amount(query, context)
    elif data in ("pay_wallet", "pay_direct", "pay_atlas"):
        await handle_payment_method_choice(query, data, user_id, context)
    elif data == "support":
        await handle_support(query, context)
    elif data == "back_to_main":
        context.user_data.pop('selected_server_id', None)
        context.user_data.pop('server_flow', None)
        await show_main_menu(query)

    # VPN status and configuration
    elif data == "refresh_status":
        await refresh_config_status(query, context)
    elif data == "extend_config":
        await show_extend_options(query, context)
    elif data.startswith(("extend_plan_", "renew_")):
        await handle_extend_selection(query, data, user_id, context)
    elif data.startswith("status_"):
        await handle_show_status(query, data[7:], user_id)
    elif data.startswith(("mini_offer_", "mini_gift_")):
        await handle_mini_app_plan(query, data, user_id, context)
    elif data.startswith(("plan_", "offer_")):
        await handle_plan_selection(query, data, user_id, context)
    elif data.startswith(("free_", "gift_")):
        await handle_free_trial(query, data, user_id, context)

    # Server selection (user side)
    elif data.startswith("select_server_"):
        await handle_server_selection(query, data, user_id, context)

    # Admin server management (must be checked BEFORE admin_)
    elif data == "admin_servers" or data.startswith("admin_server_"):
        await handle_admin_server_callback(query, data, user_id, context)
    # Admin functions
    elif data.startswith("show_all_users"):
        await handle_admin_callback(query, data, user_id, context)
    elif data.startswith("admin_"):
        await handle_admin_callback(query, data, user_id, context)
    elif data.startswith("approve_") or data.startswith("reject_"):
        await handle_admin_decision(query, data, user_id, context)
    elif data.startswith("view_receipt_"):
        await handle_view_receipt(query, data, user_id, context)

    # Support system
    elif data.startswith("support_"):
        await handle_support_callback(query, data, user_id, context)

    else:
        logger.warning(f"Unhandled callback data: {data}")
        await query.edit_message_text("گزینه نامعت��ر.")

async def show_main_menu(query):
    """Show the main menu"""
    await query.edit_message_text(
        "پلن مورد نظر خود را انتخاب کنید:",
        reply_markup=get_main_menu_keyboard()
    )


async def show_wallet_menu(query, user_id):
    """Show the wallet balance and top-up options."""
    balance = get_wallet_balance(user_id)
    await query.edit_message_text(
        f"💰 موجودی کیف پول شما: {_format_wallet_amount(balance)}\n\n"
        "از این بخش می‌توانید کیف پول خود را شارژ کنید.",
        reply_markup=get_wallet_keyboard()
    )


async def show_referral_info(query, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Show the user's referral link and current commission rate."""
    policy = get_service_policy()
    referral_percent = policy.get("referral_commission_percent", 20)
    referral_link = _build_referral_link(user_id, getattr(context.bot, "username", None))

    await query.edit_message_text(
        f"لینک دعوت شما:\n{referral_link}\n\n"
        f"برای اولین خرید هر عضو جدید، {referral_percent:g}% از مبلغ خرید به کیف پول شما افزوده می‌شود.",
        reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
    )


def _cancel_payment_keyboard():
    return InlineKeyboardMarkup([[InlineKeyboardButton("❌ انصراف", callback_data="cancel_payment")]])


async def prompt_wallet_topup_amount(query, context: ContextTypes.DEFAULT_TYPE):
    """Ask the user to enter a wallet top-up amount."""
    _clear_payment_context(context)
    if not telegram_payment_cards():
        await query.edit_message_text("شارژ با کارت فعلاً در دسترس نیست.", reply_markup=get_wallet_keyboard())
        return
    context.user_data['awaiting_wallet_topup_amount'] = True
    await query.edit_message_text(
        "مبلغ شارژ کیف پول را ارسال کنید.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("🔙 بازگشت", callback_data="wallet_menu")]
        ])
    )


async def prompt_payment_method(query, context: ContextTypes.DEFAULT_TYPE, order):
    """Ask the user to choose between wallet and direct payment."""
    _clear_payment_context(context)
    context.user_data['pending_order'] = {
        **order,
        'payment_message': (query.message.chat_id, query.message.message_id),
    }
    server_id = order.get('server_id')
    srv = get_server(server_id) if server_id else None
    server_info = f"\n🖥️ سرور: {srv['name']}" if srv else ""
    expiry_info = f"\nاعتبار: {plan_expiry_label(order['expiry_rule'])}" if order.get('expiry_rule') else ""

    await query.edit_message_text(
        f"روش پرداخت برای {order['label']} را انتخاب کنید.{server_info}{expiry_info}\n\n"
        f"مبلغ: {_format_wallet_amount(order['amount'])}",
        reply_markup=get_payment_method_keyboard(order['back_callback'], order['amount'])
    )


async def prompt_direct_receipt(query, context: ContextTypes.DEFAULT_TYPE, order):
    """Ask the user to send a receipt for a direct payment request."""
    cards = telegram_payment_cards()
    if not cards:
        await prompt_payment_method(query, context, order)
        return

    server_id = order.get('server_id')
    srv = get_server(server_id) if server_id else None
    server_info = f"\n🖥️ سرور: {srv['name']}" if srv else ""

    await query.edit_message_text(
        f"لطفاً تصویر فیش پرداخت یا شماره پیگیری را برای {order['label']} ارسال کنید.{server_info}\n\n"
        "پس از تأیید ادمین، سرویس شما فعال یا تمدید خواهد شد.\n"
        f"{get_payment_msg(cards)}",
        reply_markup=_cancel_payment_keyboard()
    )
    context.user_data['pending_order'] = order
    context.user_data['awaiting_direct_receipt'] = True
    context.user_data['receipt_message'] = (query.message.chat_id, query.message.message_id)


async def handle_check_status(query, user_id):
    """Handle the check status option"""
    configs = get_user_configs(user_id)

    if not configs:
        keyboard = get_back_to_main_button()
        reply_markup = InlineKeyboardMarkup(keyboard)
        await query.edit_message_text("سرویسی برای شما یافت نشد.", reply_markup=reply_markup)
        return

    reply_markup = get_configs_keyboard(configs)
    await query.edit_message_text("لطفا سرویس مورد نظر را انتخاب کنید:", reply_markup=reply_markup)

async def handle_show_status(query, email, user_id):
    """Show the status of a specific configuration on its server."""
    server_id = get_server_for_config(email, user_id)
    client_id = get_client_id_by_email(email, user_id)

    if not client_id or not server_id:
        await query.edit_message_text("خطا در دریافت اطلاعات سرویس.",
                                      reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    srv = get_server(server_id)
    server_name = srv['name'] if srv else server_id

    if srv and srv.get('type') == 'manual':
        expiry = get_manual_config_expiry(email, user_id, server_id)
        expiry_line = f"\nانقضا: {datetime.fromtimestamp(expiry / 1000):%Y-%m-%d %H:%M}" if expiry else ""
        message = (
            f"✅ وضعیت سرویس:\n"
            f"🖥️ سرور: {server_name}\n"
            f"📧 نام: `{email}`\n\n"
            f"⚠️ *این سرویس آمار مصرف آن به صورت خودکار قابل دریافت نیست.*{expiry_line}"
        )
        await query.edit_message_text(message, parse_mode="Markdown", reply_markup=get_config_status_keyboard())
        return

    status = get_client_status(server_id, email)
    if not status:
        await query.edit_message_text("خطا در دریافت اطلاعات سرویس.",
                                      reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    update_config_active_status(email, user_id, status['is_active'])

    vless_link = generate_vless_link(client_id, email, server_id)
    sub_link = generate_sub_link(status['subId'], server_id)
    status_icon = "✅" if status['is_active'] else "❌"
    srv = get_server(server_id)
    server_name = srv['name'] if srv else server_id

    message = (
        f"{status_icon} وضعیت سرویس:\n"
        f"🖥️ سرور: {server_name}\n"
        f"📧 نام: `{email}`\n"
        f"📊 حجم باقیمانده: {status['remaining_gb']} گیگابایت از {status['total_gb']} گیگابایت\n"
        f"⏳ زمان باقیمانده: {status['remaining_time_display']} (تا {status['expiry_date']})\n"
        f"🔌 وضعیت: {'فعال' if status['is_active'] else 'غیرفعال'}\n\n"
        f"🔗 لینک کانفیگ:\n`{vless_link}` \n"
        f"🔗 لینک سابسکریپشن :\n {sub_link}"
    )

    reply_markup = get_config_status_keyboard()
    await query.edit_message_text(message, parse_mode="Markdown", reply_markup=reply_markup)

async def handle_buy_service(query, user_id, context: ContextTypes.DEFAULT_TYPE = None):
    """Handle the buy service option - show server selection if multiple servers exist."""
    policy = get_service_policy()
    servers = [(sid, name) for sid, name in get_active_servers() if build_vpn_plans(policy, server_id=sid)]

    # Show server selection only if multiple servers exist AND user hasn't selected one yet
    if len(servers) > 1 and context is not None and not context.user_data.get('selected_server_id'):
        context.user_data['server_flow'] = 'buy'
        keyboard = get_server_selection_keyboard(
            [{'server_id': sid, 'name': name} for sid, name in servers],
            back_callback="back_to_main"
        )
        await query.edit_message_text(
            "لطفاً سرور مورد نظر خود را انتخاب کنید:",
            reply_markup=keyboard
        )
        return

    # Single server or server already selected: auto-assign default
    if context is not None and servers and not context.user_data.get('selected_server_id'):
        context.user_data['selected_server_id'] = servers[0][0]

    server_id = context.user_data.get('selected_server_id') if context else None
    srv = get_server(server_id) if server_id else None
    server_info = f"🖥️ سرور: {srv['name']}\n\n" if srv else ""

    max_config_gb = policy.get("max_config_gb", 0)
    if not max_config_gb:
        max_config_label = "نامحدود"
    else:
        val = int(max_config_gb) if float(max_config_gb).is_integer() else max_config_gb
        max_config_label = f"{val} گیگ"

    plans = build_vpn_plans(policy, server_id=server_id) if srv and srv['is_active'] else {}
    keyboard = get_vpn_plans_keyboard(plans, srv['server_ref']) if plans else []
    keyboard += get_back_to_main_button()
    reply_markup = InlineKeyboardMarkup(keyboard)

    await query.edit_message_text(
        f"{server_info}لطفاً پلن مورد نظر خود را انتخاب کنید.\n هر کانفیگ حداکثر به مقدار {max_config_label} قابل شارژ است"
        if plans else "در حال حاضر پلن خرید فعالی در دسترس نیست.",
        reply_markup=reply_markup,
    )


async def handle_buy_service_gift(query, user_id, context: ContextTypes.DEFAULT_TYPE = None):
    """Handle the buy gift service option - show server selection if multiple servers exist."""
    policy = get_service_policy()
    servers = [
        (sid, name) for sid, name in get_active_servers()
        if build_vpn_plans(policy, server_id=sid, kind='gift')
    ]

    # Show server selection if multiple servers exist and not yet chosen
    if len(servers) > 1 and context is not None and not context.user_data.get('selected_server_id'):
        context.user_data['server_flow'] = 'gift'
        keyboard = get_server_selection_keyboard(
            [{'server_id': sid, 'name': name} for sid, name in servers],
            back_callback="back_to_main"
        )
        await query.edit_message_text(
            "🎁 دریافت سرویس هدیه و تست\n\nلطفاً سرور مورد نظر خود را انتخاب کنید:",
            reply_markup=keyboard
        )
        return

    # Single server or server already chosen
    if context is not None and servers and not context.user_data.get('selected_server_id'):
        context.user_data['selected_server_id'] = servers[0][0]

    server_id = context.user_data.get('selected_server_id') if context else None
    srv = get_server(server_id) if server_id else None
    server_info = f"🖥️ سرور: {srv['name']}\n\n" if srv else ""

    plans = build_vpn_plans(policy, server_id=server_id, kind='gift') if srv and srv['is_active'] else {}
    keyboard = get_free_trial_keyboard(plans, srv['server_ref']) if plans else []
    keyboard += get_back_to_main_button()
    reply_markup = InlineKeyboardMarkup(keyboard)
    await query.edit_message_text(
        f"{server_info}لطفاً پلن هدیه مورد نظر خود را انتخاب کنید:" if plans else "در حال حاضر پلن هدیه فعالی در دسترس نیست.",
        reply_markup=reply_markup
    )

async def handle_support(query, context: ContextTypes.DEFAULT_TYPE):
    """Handle the support option"""
    await query.edit_message_text(
        "🔧 بخش پشتیبانی\n\nلطفا یکی از گزینه ها را انتخاب کنید:",
        reply_markup=get_support_keyboard()
    )

async def handle_plan_selection(query, plan_data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Handle the selection of a VPN plan."""
    if not config.ALLOW_BUY:
        reply_markup = InlineKeyboardMarkup(get_back_to_main_button())
        await query.edit_message_text("فروش فعال نیست.", reply_markup=reply_markup)
        return

    policy = get_service_policy()
    server_id = _resolve_server_id(context, user_id)
    srv = get_server(server_id) if server_id else None
    plans = build_vpn_plans(policy, server_id=server_id) if srv else {}
    if plan_data.startswith('offer_'):
        plan = next(
            (p for p in plans.values() if plan_data == f"offer_{srv['server_ref']}_{p['plan_id']}"), None
        )
    else:
        plan = plans.get(plan_data.removeprefix('plan_'))
    if not plan:
        reply_markup = InlineKeyboardMarkup(get_back_to_main_button())
        await query.edit_message_text("پلن نامعتبر است.", reply_markup=reply_markup)
        return

    if policy['max_config_gb'] > 0 and float(plan.get('gb', 0)) > policy['max_config_gb']:
        reply_markup = InlineKeyboardMarkup(get_back_to_main_button())
        await query.edit_message_text(
            f"❗ حجم این پلن از محدودیت {policy['max_config_gb']}GB بیشتر است.",
            reply_markup=reply_markup,
        )
        return

    order = _build_order(
        'service', plan['name'], plan['gb'], plan['price'],
        'buy_service', plan_key=plan['plan_key'], server_id=server_id, expiry_rule=plan['expiry_rule'],
    )
    await prompt_payment_method(query, context, order)

async def handle_free_trial(query, data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Claim an active gift on the selected server."""
    keyboard = InlineKeyboardMarkup(get_back_to_main_button())
    policy = get_service_policy()
    server_id = _resolve_server_id(context, user_id)
    server = get_server(server_id) if server_id else None
    if not server:
        await query.edit_message_text("سرور فعالی انتخاب نشده است.", reply_markup=keyboard)
        return

    gifts = build_vpn_plans(policy, server_id=server_id, kind='gift')
    legacy_gifts = {"free_1gb": "gift_legacy_1gb", "free_5gb": "gift_legacy_5gb"}
    if data in legacy_gifts:
        plan = gifts.get(legacy_gifts[data])
    else:
        plan = next(
            (p for p in gifts.values() if data == f"gift_{server['server_ref']}_{p['plan_id']}"), None
        )
    if not plan:
        await query.edit_message_text("این هدیه در سرور انتخاب‌شده فعال نیست.", reply_markup=keyboard)
        return

    gb = float(plan['gb'])
    if policy['max_config_gb'] > 0 and gb > policy['max_config_gb']:
        await query.edit_message_text("حجم این هدیه بیشتر از سقف مجاز است.", reply_markup=keyboard)
        return

    expiry_time = plan_expiry_ms(plan['expiry_rule'], policy)
    receipt = "text:درخواست هدیه رایگان" if server['type'] == 'manual' else None
    reserved, payment_id = reserve_gift_claim(user_id, plan, server_id, manual_receipt=receipt)
    if not reserved:
        await query.edit_message_text("شما قبلاً این هدیه را در این سرور دریافت یا درخواست کرده‌اید.", reply_markup=keyboard)
        return

    provisioned = payment_id is not None
    try:
        if payment_id is not None:
            order = _build_order(
                'gift', plan['name'], gb, 0, 'buy_service_gift',
                plan_key=plan['plan_key'], server_id=server_id, expiry_rule=plan['expiry_rule'],
            )
            await _send_payment_notification(context, payment_id, query.from_user, order, receipt, 'gift')
            await query.edit_message_text("درخواست هدیه برای ادمین ارسال شد.", reply_markup=keyboard)
            return

        email = f"u{user_id}_{random_suffix()}@gift"
        client_id, error = create_client(
            server_id, email, int(round(gb * 1024 ** 3)), expiry_time, require_confirmed_result=True
        )
        if error or not client_id:
            raise RuntimeError(error or "No client ID returned")
        provisioned = True
        save_new_config(user_id, email, client_id, gb, server_id=server_id)
        vless_link = generate_vless_link(client_id, email, server_id)
        await query.edit_message_text(
            f"🎉 هدیه شما آماده شد!\n\n🔗 لینک کانفیگ:\n`{vless_link}`",
            parse_mode="Markdown",
            reply_markup=keyboard,
        )
    except ClientCreationUncertain:
        logger.exception("Gift plan %s on server %s needs reconciliation for %s", plan['plan_id'], server_id, email)
        await query.edit_message_text("وضعیت ساخت هدیه نامشخص است. لطفاً با پشتیبانی تماس بگیرید.", reply_markup=keyboard)
    except Exception:
        if not provisioned:
            release_gift_claim(user_id, plan['plan_id'], server_id)
        logger.exception("Could not fulfill gift plan %s on server %s", plan['plan_id'], server_id)
        await query.edit_message_text("خطا در ایجاد هدیه. در صورت تکرار با پشتیبانی تماس بگیرید.", reply_markup=keyboard)


async def start_atlas_checkout(user_id, context, order, send):
    try:
        text, keyboard = await atlaspay.checkout(user_id, order)
    except Exception as exc:
        logger.warning("Atlas Pay checkout failed (%s)", type(exc).__name__)
        await context.bot.send_message(chat_id=user_id, text="ساخت سفارش اطلس‌پی ممکن نشد. دوباره تلاش کنید.")
        return
    _clear_payment_context(context)
    await send(text, reply_markup=keyboard, parse_mode="HTML", disable_web_page_preview=True)


ATLAS_MESSAGES = {
    "waiting": "پرداخت هنوز تأیید نشده است. در صورت واریز مجدد پرداخت نکنید.",
    "expired": "مهلت پرداخت گذشته است. اگر واریز کرده‌اید با پشتیبانی تماس بگیرید.",
    "rejected": "پرداخت رد شد. اگر واریز کرده‌اید با پشتیبانی تماس بگیرید.",
    "cancelled": "سفارش لغو شده است.",
    "approved": "پرداخت قبلاً تأیید شده است.",
    "pending": "پرداخت تأیید شد. درخواست برای تحویل دستی به پشتیبانی ارسال شد.",
    "atlas_review": "پرداخت نیاز به بررسی پشتیبانی دارد. لطفاً مجدد پرداخت نکنید.",
    "atlas_processing": "پرداخت تأیید شده و در حال پردازش است.",
}


async def notify_atlas_review(context, row, received, reason):
    amount = f"{received:,}" if received is not None else "نامشخص"
    for admin in ADMIN_IDS:
        try:
            await context.bot.send_message(
                chat_id=admin,
                text=(f"⚠️ اطلس‌پی | {reason}\nسفارش {row['order_id']} | پرداخت {row['payment_id']}\n"
                      f"کاربر {row['user_id']} | مبلغ فاکتور {row['total_toman']:,} تومان\n"
                      f"مبلغ دریافتی: {amount} تومان\nپیش از تحویل، وضعیت سفارش و سرویس را بررسی کنید."),
            )
        except Exception:
            logger.warning("Atlas Pay admin notification failed for payment %s", row['payment_id'])


async def check_atlas_payment(pid, context, requester=None):
    row = db.get_atlas_order(pid)
    if not row or (requester is not None and requester != row["user_id"]):
        return
    uid = row["user_id"]
    state = row["status"]
    if state != "atlas_waiting":
        if requester:
            await context.bot.send_message(chat_id=uid, text=ATLAS_MESSAGES.get(state, ATLAS_MESSAGES["atlas_review"]))
        return

    now = int(time.time())
    # Continue less frequent checks after expiry, including late manual confirmations.
    age = now - row["deadline"]
    delay = 20 if age < 0 else (300 if age <= 6 * 3600 else 3600)
    db.defer_atlas_order(pid, now + delay)
    try:
        state, received = await atlaspay.verify(row, interactive=requester is not None)
    except Exception as exc:
        logger.warning("Atlas Pay verification failed for payment %s (%s)", pid, type(exc).__name__)
        if requester:
            await context.bot.send_message(chat_id=uid, text="استعلام ممکن نشد. کمی بعد دوباره بررسی کنید.")
        return
    if state in ("waiting", "expired"):
        if state == "expired" and age > 7 * 3600:
            # Keep the owner's Verify button usable without polling abandoned orders forever.
            db.defer_atlas_order(pid, 2**62)
        if requester:
            await context.bot.send_message(chat_id=uid, text=ATLAS_MESSAGES[state])
        return
    record = get_payment_record(pid)
    if not record:
        return
    if state == "disputed":
        state = "atlas_review"
    if state in ("pending", "atlas_processing") and record["payment_type"] == "extension":
        email = record["target_email"]
        if (not email or get_client_id_by_email(email, uid) != record["target_client_id"]
                or get_server_for_config(email, uid) != record["server_id"]):
            state = "atlas_review"
    if not db.claim_atlas_payment(pid, state, received):
        return
    if state == "atlas_processing":
        try:
            await deliver_paid_service(record, record["server_id"], context)
            return
        except Exception as exc:
            logger.warning("Atlas Pay fulfillment failed for payment %s (%s)", pid, type(exc).__name__)
            # A panel write may already have succeeded. Never automatically replay it.
            if get_payment_record(pid)["status"] == "approved":
                await notify_atlas_review(context, row, received, "تحویل ثبت شد؛ ارسال پیام ناموفق بود")
                return
            state = "atlas_review"
            update_payment_status(pid, state)
    if state == "atlas_review":
        await notify_atlas_review(context, row, received, "نیاز به بررسی دستی")
    elif state == "pending":
        for admin in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin,
                    text=f"اطلس‌پی تأیید شد | تحویل دستی #{pid}\nکاربر {uid} | {record['plan']} | {record['server_id']}",
                    reply_markup=get_admin_approval_keyboard(pid),
                )
            except Exception:
                logger.warning("Manual Atlas Pay notification failed for payment %s", pid)
    text = ATLAS_MESSAGES[state]
    if state == "approved":
        text = f"✅ کیف پول شما به مبلغ {row['amount']:,.0f} تومان شارژ شد."
    await context.bot.send_message(chat_id=uid, text=f"اطلس‌پی #{row['order_id']}\n{text}",
                                   reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))


async def poll_atlas_payments(context):
    limit = asyncio.Semaphore(4)

    async def check(pid):
        async with limit:
            try:
                await check_atlas_payment(pid, context)
            except Exception as exc:
                logger.warning("Atlas Pay check failed for payment %s (%s)", pid, type(exc).__name__)

    await asyncio.gather(*(check(pid) for pid in db.due_atlas_orders(int(time.time()))))


async def handle_payment_method_choice(query, data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Handle wallet or direct payment selection for a pending order."""
    order = context.user_data.get('pending_order')
    payment_message = (query.message.chat_id, query.message.message_id)
    if not order or order.get('payment_message', payment_message) != payment_message:
        if data == "pay_atlas":
            # A second tap can arrive after the checkout links replaced this keyboard.
            return
        await query.edit_message_text(
            "اطلاعات پرداخت یافت نشد.",
            reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
        )
        return

    if not _order_is_available(order):
        _clear_payment_context(context)
        await query.edit_message_text("این پلن دیگر در دسترس نیست.", reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    if data == 'pay_atlas':
        if not atlaspay.eligible(order['amount']) or (order['kind'] == "service" and not config.ALLOW_BUY):
            await query.edit_message_text("پرداخت با اطلس‌پی برای این سفارش در دسترس نیست.")
            return
        if query.message.chat_id != user_id:
            await query.edit_message_text("لطفاً از گفت‌وگوی خصوصی با ربات استفاده کنید.")
            return
        await start_atlas_checkout(user_id, context, order, query.edit_message_text)
        return

    if data == 'pay_wallet':
        success = await _fulfill_order_with_wallet(query, user_id, context, order)
        if success:
            _clear_payment_context(context)
        return

    if data == 'pay_direct':
        await prompt_direct_receipt(query, context, order)
        return

    await query.edit_message_text(
        "روش پرداخت نامعتبر است.",
        reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
    )


def _order_is_available(order):
    server_id = order.get('server_id')
    server = get_server(server_id) if server_id else None
    if not server or not server['is_active']:
        return False
    policy = get_service_policy()
    if order['plan_key'] not in build_vpn_plans(policy, server_id=server_id):
        return False
    try:
        plan_expiry_ms(order.get('expiry_rule'), policy)
    except ValueError:
        return False
    return True


async def process_receipt_submission(update: Update, context: ContextTypes.DEFAULT_TYPE, photo_file_id=None,
                                     text_data=None):
    keyboard = get_back_to_main_button()
    user_id = update.effective_user.id

    # Prefix text submissions so the bot knows how to display them later
    receipt_ref = f"text:{text_data}" if text_data else photo_file_id

    if context.user_data.get('awaiting_wallet_topup_receipt'):
        amount = context.user_data.get('wallet_topup_amount')
        if amount is None:
            await update.message.reply_text("ابتدا مبلغ شارژ را ارسال کنید.")
            return

        order = _build_order('wallet_topup', f"شارژ کیف پول {amount:g}", 0, amount, 'wallet_menu')
        payment_id = save_payment_request(
            user_id,
            order['label'],
            receipt_ref,
            payment_type='wallet_topup',
            amount=amount,
            plan_key='wallet_topup',
            plan_gb=0,
            server_id=None,
        )
        await _send_payment_notification(context, payment_id, update.effective_user, order, receipt_ref, 'wallet_topup')

        await update.message.reply_text(
            f"فیش/شماره پیگیری شارژ کیف پول شما دریافت شد و در انتظار تأیید ادمین است.\n"
            f"مبلغ درخواستی: {_format_wallet_amount(amount)}",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        _clear_payment_context(context)
        return

    if context.user_data.get('awaiting_direct_receipt') and context.user_data.get('pending_order'):
        order = context.user_data['pending_order']
        if not _order_is_available(order):
            _clear_payment_context(context)
            await update.message.reply_text("این پلن دیگر در دسترس نیست.", reply_markup=InlineKeyboardMarkup(keyboard))
            return
        payment_type = 'extension' if order['kind'] == 'extension' else 'service'
        payment_id = save_payment_request(
            user_id,
            order['label'],
            receipt_ref,
            payment_type=payment_type,
            amount=order['amount'],
            target_email=order.get('email'),
            target_client_id=order.get('client_id'),
            plan_key=order.get('plan_key'),
            plan_gb=order.get('gb'),
            server_id=order.get('server_id'),
            expiry_rule=order.get('expiry_rule'),
        )
        await _send_payment_notification(context, payment_id, update.effective_user, order, receipt_ref, payment_type)

        await update.message.reply_text(
            "فیش/شماره پیگیری پرداخت شما دریافت شد و در انتظار تأیید ادمین است.\n"
            "پس از تأیید، سرویس برای شما فعال یا تمدید خواهد شد.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        _clear_payment_context(context)
        return


async def handle_receipt(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle receipt photos sent by users"""
    if not update.message.photo:
        return

    if context.user_data.get('awaiting_wallet_topup_receipt') or (
            context.user_data.get('awaiting_direct_receipt') and context.user_data.get('pending_order')):
        photo = update.message.photo[-1]
        await process_receipt_submission(update, context, photo_file_id=photo.file_id)
    else:
        keyboard = get_back_to_main_button()
        await update.message.reply_text(
            "لطفاً ابتدا از منوی خرید یا کیف پول یکی از گزینه‌ها را انتخاب کنید.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )

# Admin handling functions
async def handle_admin_extend_all(query, context, data):
    if query.from_user.id not in ADMIN_IDS:
        await query.answer("دسترسی رد شد.")
        return

    if data == "admin_extend_all":
        servers = get_active_servers()
        if not servers:
            await query.edit_message_text("هیچ سرور فعالی یافت نشد.", reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("برگشت", callback_data="admin_menu")]]))
            return
        full_servers = [get_server(s[0]) for s in servers]
        await query.edit_message_text("سرور مورد نظر برای افزایش زمان را انتخاب کنید:", reply_markup=get_admin_extend_server_keyboard(full_servers))

    elif data.startswith("admin_ext_srv_"):
        server_id = data.replace("admin_ext_srv_", "")
        target_name = "همه سرورها" if server_id == "all" else f"سرور {server_id}"
        await query.edit_message_text(
            f"تعداد روز برای افزایش زمان کلاینت‌های {target_name} را انتخاب کنید:",
            reply_markup=get_extend_all_client_day(server_id)
        )

    elif data.startswith("admin_ext_days_"):
        # Format: admin_ext_days_{server_id}_{days}
        parts = data.removeprefix("admin_ext_days_").rsplit("_", 1)
        server_id = parts[0]
        day = int(parts[1])

        configs = get_all_configs_with_users()
        c = 0
        for config in configs:
            config_id = config['client_id']
            user_id = config['user_id']
            email = config['email']
            cfg_server_id = config.get('server_id')

            if not cfg_server_id:
                continue

            # Skip if we selected a specific server and this config belongs to a different one
            if server_id != 'all' and str(cfg_server_id) != str(server_id):
                continue

            server = get_server(cfg_server_id)
            if not server or server['type'] == 'manual':
                continue
            status = get_client_status(cfg_server_id, email)
            if not status:
                continue
            expiry_time = plan_expiry_ms(
                f'{day}d', {}, current_expiry_ms=status.get('expiry_time_ms') or 0
            )
            success, err = extend_client(cfg_server_id, email, config_id, 0, expiry_time)
            if success:
                update_config_total_gb(email, user_id, 0)
                c += 1

        key = InlineKeyboardMarkup([[InlineKeyboardButton("برگشت", callback_data="admin_menu")]])
        await query.edit_message_text(f"✅ زمان {c} کلاینت با موفقیت افزایش یافت.", reply_markup=key)


async def admin_atlas_settings(query, data):
    actions = {
        "admin_atlas_on": ("atlas_enabled", True),
        "admin_atlas_off": ("atlas_enabled", False),
        "admin_atlas_proxy": ("atlas_proxy", True),
        "admin_atlas_direct": ("atlas_proxy", False),
        "admin_atlas_env": ("atlas_proxy", None),
    }
    notice = ""
    if data == "admin_atlas_test" and config.ATLASPAY_API_KEY:
        await query.edit_message_text("در حال بررسی اتصال به اطلس‌پی…")
        try:
            await atlaspay.request("GET", "/account")
            notice = "✅ اتصال به حساب اطلس‌پی موفق بود."
        except Exception as exc:
            logger.warning("Atlas Pay connection test failed (%s)", type(exc).__name__)
            notice = "❌ اتصال به حساب اطلس‌پی ناموفق بود."
    elif data in actions:
        key, value = actions[data]
        if key == "atlas_enabled" and value and not config.ATLASPAY_API_KEY:
            notice = "کلید ATLASPAY_API_KEY تنظیم نشده است."
        elif key == "atlas_proxy" and value and not config.TELEGRAM_PROXY_URL:
            notice = "آدرس TELEGRAM_PROXY_URL تنظیم نشده است."
        else:
            db.set_atlas_setting(key, value)
    active = atlaspay.enabled()
    proxy = atlaspay.use_proxy()
    rows = [[InlineKeyboardButton("غیرفعال کردن اطلس‌پی" if active else "فعال کردن اطلس‌پی",
                                  callback_data="admin_atlas_off" if active else "admin_atlas_on")],
            [InlineKeyboardButton("اتصال مستقیم" if proxy else "استفاده از پروکسی",
                                  callback_data="admin_atlas_direct" if proxy else "admin_atlas_proxy")]]
    if config.ATLASPAY_API_KEY:
        rows.append([InlineKeyboardButton("🔎 تست اتصال اطلس‌پی", callback_data="admin_atlas_test")])
    if "atlas_proxy" in db.atlas_settings():
        rows.append([InlineKeyboardButton("بازگشت به تنظیمات محیط", callback_data="admin_atlas_env")])
    rows.append([InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")])
    text = ("💳 تنظیمات اطلس‌پی\n"
            f"پرداخت جدید: {'✅ فعال' if active else '❌ غیرفعال'}\n"
            f"اتصال: {'پروکسی' if proxy else 'مستقیم'}\n"
            "با غیرفعال کردن، بررسی سفارش‌های قبلی ادامه دارد.")
    if not config.ATLASPAY_API_KEY:
        rows.pop(0)
        text = "کلید ATLASPAY_API_KEY تنظیم نشده است.\n" + text
    if notice and notice not in text:
        text += "\n" + notice
    await query.edit_message_text(text, reply_markup=InlineKeyboardMarkup(rows))


async def handle_admin_callback(query, data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Handle admin panel callbacks"""
    if user_id not in ADMIN_IDS:
        await query.answer("دسترسی رد شد.")
        return

    context.user_data.pop('plan_form', None)
    context.user_data.pop('awaiting_manual_config', None)
    if data == "admin_atlas" or data.startswith("admin_atlas_"):
        await admin_atlas_settings(query, data)
    elif data == "admin_pending":
        await show_pending_approvals(query)
    elif query.data.startswith("admin_users") or query.data.startswith("show_all_users"):
        await show_all_users(query)
    elif data == "admin_tickets":
        await show_all_tickets(query)
    elif data == "admin_manage_clients":
        await show_all_clients(query, context)
    elif data == "admin_broadcast":
        context.user_data['awaiting_broadcast'] = True
        await query.edit_message_text(
            "لطفا پیام خود را برای ارسال به همه کاربران وارد کنید:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ انصراف", callback_data="admin_menu")]
            ])
        )

        # NEW: Admin direct message to a specific user
    elif data == "admin_msg_user":
        context.user_data['awaiting_admin_msg_user'] = True
        await query.edit_message_text(
            "✉️ **ارسال پیام مستقیم به کاربر**\n\n"
            "لطفاً آیدی عددی کاربر و متن پیام را با فرمت `user_id|متن پیام` بفرستید.\n"
            "مثال: `123456789|سلام، قطعی سرور برطرف شد.`\n\n"
            "برای لغو /admin را بزنید.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]])
        )
    elif data == "admin_service_policy":
        await show_service_policy(query)
    elif data == "admin_service_policy_set_max_gb":
        await prompt_service_policy_max_gb(query, context)
    elif data == "admin_service_policy_set_expiry_date":
        await prompt_service_policy_expiry_date(query, context)
    elif data == "admin_service_policy_set_referral_percent":
        await prompt_service_policy_referral_percent(query, context)
    elif data.startswith("admin_view_ticket_"):
        ticket_id = int(data.split("_")[3])
        await show_ticket_messages_admin(query, ticket_id)
    elif data == "admin_menu":
        await show_admin_menu(query)
    elif data == "admin_plans":
        await show_admin_plans(query)
    elif data.startswith("admin_plan_"):
        await handle_admin_plan_callback(query, data, context)
    # Client management callbacks
    elif data.startswith("admin_clients_page_"):
        page = int(data.split("_")[-1])
        await show_all_clients(query, context, page)
    elif data.startswith("admin_delete_client_"):
        client_id = data.split("_")[3]
        await confirm_delete_client(query, client_id)
    elif data.startswith("admin_confirm_delete_"):
        client_id = data.split("_")[3]
        await delete_client_handler(query, client_id)
    elif data.startswith("admin_cancel_delete_"):
        client_id = data.split("_")[3]
        await cancel_delete_client(query, client_id, context)
    elif data.startswith("admin_buy_allow"):
        await show_buy_allow(query, data)
    elif data.startswith("admin_extend_all") or data.startswith("admin_ext_"):
        await handle_admin_extend_all(query, context, data)
    elif data == "admin_charge_wallet":
        context.user_data['awaiting_user_wallet_charge'] = True
        await query.edit_message_text(
            "💰 **شارژ کیف پول کاربر**\n\n"
            "لطفاً آیدی عددی کاربر و مبلغ را با فرمت `user_id|amount` بفرستید.\n"
            "مثال: `123456789|50000`\n"
            "*(برای کاهش موجودی از عدد منفی استفاده کنید، مثلاً `-50000`)*\n\n"
            "برای لغو /admin را بزنید.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]])
        )

    elif data == "admin_assign_config":
        context.user_data['awaiting_admin_assign_userid'] = True
        await query.edit_message_text(
            "➕ **ایجاد کانفیگ برای کاربر**\n\n"
            "لطفاً **آیدی عددی کاربری** که می‌خواهید برایش کانفیگ بسازید را ارسال کنید:\n\n"
            "برای لغو /admin را بزنید.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]])
        )

    elif data.startswith("admin_assign_srv_"):
        server_id = data.replace("admin_assign_srv_", "")
        context.user_data['admin_assign_server_id'] = server_id

        policy = get_service_policy()
        plans = build_vpn_plans(policy, server_id=server_id)
        keyboard = []
        for plan_key, plan in plans.items():
            label = f"{plan['name']} | {plan['gb']:g} گیگ | {plan_expiry_label(plan['expiry_rule'])}"
            keyboard.append([InlineKeyboardButton(label, callback_data=f"admin_assign_plan_{plan['plan_id']}")])
        keyboard.append([InlineKeyboardButton("🔙 لغو", callback_data="admin_menu")])

        await query.edit_message_text("لطفاً پلن مورد نظر را برای این کاربر انتخاب کنید:",
                                      reply_markup=InlineKeyboardMarkup(keyboard))

    elif data.startswith("admin_assign_plan_"):
        plan_key = data.replace("admin_assign_plan_", "")
        target_uid = context.user_data.get('admin_assign_target_uid')
        server_id = context.user_data.get('admin_assign_server_id')

        server = get_server(server_id) if server_id else None
        if not target_uid or not server or not server['is_active'] or server['type'] == 'manual':
            await query.edit_message_text("❌ اطلاعات نشست منقضی شده است. لطفا دوباره تلاش کنید.",
                                          reply_markup=InlineKeyboardMarkup(
                                              [[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]]))
            return

        policy = get_service_policy()
        plans = build_vpn_plans(policy, server_id=server_id)
        plan = next((p for p in plans.values() if str(p['plan_id']) == plan_key), None) or plans.get(plan_key)
        if not plan:
            await query.edit_message_text("❌ پلن نامعتبر.", reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]]))
            return

        plan_gb = float(plan['gb'])
        suffix = random_suffix()
        email = f"u{target_uid}_{suffix}@vpn"

        total_bytes = int(round(plan_gb * (1024 ** 3)))
        expiry_time = plan_expiry_ms(plan['expiry_rule'], policy)

        cid, error = create_client(server_id, email, total_bytes, expiry_time)
        if error:
            await query.edit_message_text(f"❌ خطا در ساخت کانفیگ: {error}", reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]]))
            return

        save_new_config(target_uid, email, cid, plan_gb, server_id=server_id)
        vless_link = generate_vless_link(cid, email, server_id)

        await query.edit_message_text(
            f"✅ کانفیگ با موفقیت برای کاربر `{target_uid}` ساخته شد.\n\n`{vless_link}`",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]])
        )

        # Auto-notify user of the gift
        try:
            await context.bot.send_message(
                chat_id=target_uid,
                text=f"🎁 یک سرویس جدید توسط ادمین برای شما ایجاد شد!\n\nحجم: {plan_gb} گیگ\n\n🔗 لینک کانفیگ:\n`{vless_link}`",
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.error(f"Failed to notify user {target_uid}: {e}")

        context.user_data.pop('admin_assign_target_uid', None)
        context.user_data.pop('admin_assign_server_id', None)
    elif data == "admin_cards":
        cards = get_all_payment_cards()
        await query.edit_message_text("💳 مدیریت شماره کارت‌ها:", reply_markup=get_admin_cards_keyboard(cards))

    elif data == "admin_card_add":
        context.user_data['awaiting_payment_card_add'] = True
        await query.edit_message_text(
            "لطفاً شماره کارت و نام صاحب کارت را با فرمت `شماره‌کارت|نام` بفرستید.\n"
            "مثال: `6037991122334455|علی محمدی`\n\n"
            "برای لغو /admin را بزنید.",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_cards")]])
        )

    elif data.startswith("admin_card_edit_"):
        card_id = data.replace("admin_card_edit_", "")
        await query.edit_message_text("عملیات مورد نظر روی این کارت را انتخاب کنید:",
                                      reply_markup=get_admin_card_actions_keyboard(card_id))

    elif data.startswith("admin_card_toggle_"):
        card_id = data.replace("admin_card_toggle_", "")
        toggle_payment_card(card_id)
        cards = get_all_payment_cards()
        await query.edit_message_text("✅ وضعیت کارت تغییر کرد.\n💳 مدیریت شماره کارت‌ها:",
                                      reply_markup=get_admin_cards_keyboard(cards))

    elif data.startswith("admin_card_delete_"):
        card_id = data.replace("admin_card_delete_", "")
        delete_payment_card(card_id)
        cards = get_all_payment_cards()
        await query.edit_message_text("🗑️ کارت با موفقیت حذف شد.\n💳 مدیریت شماره کارت‌ها:",
                                      reply_markup=get_admin_cards_keyboard(cards))

async def show_admin_menu(query):
    """Show the admin menu"""
    await query.edit_message_text(
        "🔐 پنل مدیریت\n\nلطفا یک گزینه را انتخاب کنید:",
        reply_markup=get_admin_menu_keyboard()
    )


async def show_admin_plans(query):
    """Show the shared catalog, including hidden plans."""
    keyboard = []
    for plan in get_vpn_plans(include_inactive=True, kind=None):
        icon = "🎁" if plan['kind'] == 'gift' else "💳"
        state = "✅" if plan['is_active'] else "⛔"
        label = f"{state} {icon} {plan['name']} | {plan['gb']:g} گیگ | {plan_expiry_label(plan['expiry_rule'])}"
        keyboard.append([InlineKeyboardButton(label, callback_data=f"admin_plan_details_{plan['plan_id']}")])

    keyboard.extend([
        [
            InlineKeyboardButton("➕ پلن خرید", callback_data="admin_plan_add_paid"),
            InlineKeyboardButton("➕ پلن هدیه", callback_data="admin_plan_add_gift"),
        ],
        [InlineKeyboardButton("🖥️ فعال‌سازی پلن برای سرورها", callback_data="admin_servers")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")],
    ])
    await query.edit_message_text("مدیریت پلن‌ها:", reply_markup=InlineKeyboardMarkup(keyboard))


async def handle_admin_plan_callback(query, data, context):
    if query.from_user.id not in ADMIN_IDS:
        return

    action, _, value = data.removeprefix('admin_plan_').partition('_')
    back = [InlineKeyboardButton("🔙 فهرست پلن‌ها", callback_data="admin_plans")]
    plan = None
    if action != 'add':
        catalog = get_vpn_plans(include_inactive=True, kind=None)
        plan = next((p for p in catalog if str(p['plan_id']) == value or p['plan_key'] == value), None)
        if not plan:
            await query.edit_message_text("پلن یافت نشد.", reply_markup=InlineKeyboardMarkup([back]))
            return

    if action == 'details':
        plan_id = plan['plan_id']
        state_label = "غیرفعال کردن در همه سرورها" if plan['is_active'] else "فعال کردن در سرورهای انتخاب‌شده"
        keyboard = [
            [InlineKeyboardButton("✏️ ویرایش پلن", callback_data=f"admin_plan_edit_{plan_id}")],
            [InlineKeyboardButton(state_label, callback_data=f"admin_plan_toggle_{plan_id}")],
        ]
        if plan['kind'] == 'paid':
            keyboard.append([InlineKeyboardButton("حذف پلن", callback_data=f"admin_plan_confirm_{plan_id}")])
        await query.edit_message_text(
            f"{plan['name']} | {plan['gb']:g} گیگ | {plan_expiry_label(plan['expiry_rule'])}",
            reply_markup=InlineKeyboardMarkup(keyboard + [back]),
        )
        return

    if action == 'confirm' and plan['kind'] == 'paid':
        await query.edit_message_text(
            f"پلن «{plan['name']}» حذف شود؟",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("حذف پلن", callback_data=f"admin_plan_delete_{plan['plan_id']}")],
                back,
            ]),
        )
        return

    if action == 'delete' and plan['kind'] == 'paid':
        delete_vpn_plan(plan['plan_key'])
        await show_admin_plans(query)
        return

    if action == 'toggle':
        update_plan_active(plan['plan_id'], not plan['is_active'])
        await show_admin_plans(query)
        return

    if action not in {'add', 'edit'}:
        return

    kind = plan['kind'] if plan else ('gift' if value == 'gift' else 'paid')
    context.user_data.pop('assign_client_id', None)
    context.user_data['plan_form'] = {'plan': plan, 'kind': kind}
    if kind == 'gift':
        form_format = "نام|گیگ|مدت یا تاریخ\nمثال: هدیه|2|10d"
    else:
        form_format = "نام|گیگ|قیمت به تومان|مدت یا تاریخ\nمثال: ویژه|10|50000|30d"
    existing = ""
    if plan:
        price = f"|{plan['price']:g}" if kind == 'paid' else ""
        expiry = plan['expiry_rule'] or get_service_policy()['global_expiry_date']
        existing = f"\n\nمقدار فعلی: {plan['name']}|{plan['gb']:g}{price}|{expiry}"
    await query.edit_message_text(
        f"{form_format}\nبرای تاریخ ثابت از YYYY-MM-DD استفاده کنید.{existing}",
        reply_markup=InlineKeyboardMarkup([back]),
    )


async def show_admin_server_plans(query, server):
    server_id = server['server_id']
    server_ref = server['server_ref']
    keyboard = []
    for plan in get_vpn_plans(include_inactive=True, kind=None, server_id=server_id):
        icon = "🎁" if plan['kind'] == 'gift' else "💳"
        state = "✅" if plan['server_active'] else "⛔"
        paused = " (توقف سراسری)" if not plan['is_active'] else ""
        label = f"{state} {icon} {plan['name']} | {plan['gb']:g} گیگ{paused}"
        enabled = int(not plan['server_active'])
        keyboard.append([
            InlineKeyboardButton(label, callback_data=f"admin_server_offer_{server_ref}_{plan['plan_id']}_{enabled}")
        ])
    keyboard.extend([
        [InlineKeyboardButton("🛠️ ایجاد یا ویرایش پلن", callback_data="admin_plans")],
        [InlineKeyboardButton("🔙 بازگشت به سرور", callback_data=f"admin_server_edit_{server_id}")],
    ])
    await query.edit_message_text(
        f"پلن‌های سرور {server['name']}\nبرای تغییر وضعیت، روی پلن بزنید.",
        reply_markup=InlineKeyboardMarkup(keyboard),
    )


async def handle_admin_server_callback(query, data, user_id, context):
    """Admin server management callbacks."""
    if user_id not in ADMIN_IDS:
        await query.answer("دسترسی رد شد.")
        return

    context.user_data.pop('plan_form', None)
    context.user_data.pop('awaiting_manual_config', None)
    if data == "admin_servers":
        await show_admin_servers(query)

    elif data.startswith(("admin_server_route_", "admin_server_dns_", "admin_server_test_")):
        action, _, ref = data.removeprefix("admin_server_").partition("_")
        if action != "test":
            choice, _, ref = ref.partition("_")
            if choice not in ("0", "1", "env"):
                return
        srv = next((s for s in get_all_servers(include_inactive=True) if str(s["server_ref"]) == ref), None)
        if not srv or srv.get("type") == "manual":
            await show_admin_servers(query)
            return
        server_id = srv["server_id"]
        notice = ""
        if action == "test":
            await query.edit_message_text("در حال بررسی اتصال به پنل…")
            ok = await asyncio.to_thread(login_to_xui, server_id, force=True)
            notice = "✅ ورود به پنل موفق بود." if ok else "❌ اتصال یا ورود به پنل ناموفق بود."
        elif action == "dns":
            if uses_proxy(srv, server_id) and config.TELEGRAM_PROXY_URL.lower().startswith("socks5://"):
                db.set_server_local_dns(server_id, None if choice == "env" else choice == "1")
            else:
                notice = "انتخاب DNS فقط برای اتصال با پروکسی SOCKS5 امکان‌پذیر است."
        elif choice == "1" and not config.TELEGRAM_PROXY_URL:
            notice = "آدرس TELEGRAM_PROXY_URL تنظیم نشده است."
        else:
            db.set_server_proxy(server_id, None if choice == "env" else choice == "1")
        await show_admin_server_detail(query, server_id, notice)

    elif data.startswith("admin_server_plans_"):
        server = get_server(data.removeprefix("admin_server_plans_"))
        if server:
            context.user_data['admin_plan_server'] = server['server_id']
            await show_admin_server_plans(query, server)
        else:
            await show_admin_servers(query)

    elif data.startswith("admin_server_offer_"):
        parts = data.removeprefix("admin_server_offer_").split("_")
        server_id = context.user_data.get('admin_plan_server')
        server = get_server(server_id) if server_id else None
        if (
            server and len(parts) == 3 and parts[0] == str(server['server_ref'])
            and parts[1].isascii() and parts[1].isdigit() and parts[2] in {'0', '1'}
        ):
            set_server_plan_active(server_id, int(parts[1]), parts[2] == '1')
            await show_admin_server_plans(query, server)
        else:
            await show_admin_servers(query)

    elif data == "admin_server_add":

        context.user_data['awaiting_server_create'] = True

        await query.edit_message_text(

            "برای افزودن سرور جدید، لطفاً یک **شناسه انگلیسی منحصر به فرد** (مثلاً `de1` یا `nl2`) برای سرور ارسال کنید:\n\n"

            "پس از ثبت شناسه، می‌توانید سایر اطلاعات (آدرس، یوزرنیم، پسورد و...) را به صورت دکمه‌ای وارد کنید.\n\n"

            "برای لغو /admin را بزنید.",

            parse_mode="Markdown",

            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_servers")]])

        )


    elif data.startswith("admin_server_edit_fields_"):

        server_id = data.replace("admin_server_edit_fields_", "")

        await query.edit_message_text(

            f"چه بخشی از سرور {server_id} را میخواهید ویرایش کنید؟",

            reply_markup=get_admin_server_fields_keyboard(server_id)

        )


    elif data.startswith("admin_server_setfield_"):

        # Format: admin_server_setfield_{server_id}_{field}

        parts = data.replace("admin_server_setfield_", "").split("_", 1)

        server_id = parts[0]

        field = parts[1]

        context.user_data['awaiting_server_field_edit'] = {

            'server_id': server_id,

            'field': field

        }

        field_names_fa = {

            'name': 'نام سرور', 'url': 'آدرس پنل (URL)', 'username': 'نام کاربری',

            'password': 'رمز عبور', 'inbound_id': 'شناسه Inbound', 'host': 'Host/IP',

            'port': 'پورت', 'sni': 'SNI', 'vless_text': 'متن VLESS',

            'sub_port': 'پورت ساب', 'sub_path': 'مسیر ساب'

        }

        await query.edit_message_text(

            f"لطفاً مقدار جدید برای `{field_names_fa.get(field, field)}` در سرور {server_id} را ارسال کنید:\n\n"

            "برای لغو /admin را بزنید.",

            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🔙 بازگشت", callback_data=f"admin_server_edit_fields_{server_id}")]])

        )

    elif data.startswith("admin_server_edit_"):
        server_id = data.replace("admin_server_edit_", "")
        await show_admin_server_detail(query, server_id)

    elif data.startswith("admin_server_toggle_type_"):
        server_id = data.replace("admin_server_toggle_type_", "")
        srv = get_server(server_id)
        if srv:
            new_type = 'manual' if srv.get('type', 'xui') == 'xui' else 'xui'
            save_server(
                server_id=srv['server_id'], name=srv['name'], url=srv['url'],
                username=srv['username'], password=srv['password'], inbound_id=srv['inbound_id'],
                host=srv.get('host', ''), port=srv.get('port', 443), sni=srv.get('sni', ''),
                vless_text=srv.get('vless_text', ''), sub_port=srv.get('sub_port', 0),
                sub_path=srv.get('sub_path', 'sub'), is_active=srv.get('is_active', True),
                sort_order=srv.get('sort_order', 0), server_type=new_type
            )
        await show_admin_server_detail(query, server_id)

    elif data.startswith("admin_server_toggle_"):
        server_id = data.replace("admin_server_toggle_", "")
        srv = get_server(server_id)
        if srv:
            toggle_server_active(server_id, not srv['is_active'])
        await show_admin_server_detail(query, server_id)

    elif data.startswith("admin_server_delete_"):
        server_id = data.replace("admin_server_delete_", "")
        ok, err = delete_server(server_id)
        if ok:
            await query.edit_message_text(
                f"✅ سرور {server_id} حذف شد.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_servers")]])
            )
        else:
            await query.edit_message_text(
                f"❌ خطا در حذف سرور: {err}",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_servers")]])
            )


async def show_admin_servers(query):
    """Show list of servers for admin."""
    servers = get_all_servers(include_inactive=True)
    if not servers:
        await query.edit_message_text(
            "هیچ سروری ثبت نشده است.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("➕ افزودن سرور جدید", callback_data="admin_server_add")],
                [InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]
            ])
        )
        return
    await query.edit_message_text(
        "🖥️ مدیریت سرورها:",
        reply_markup=get_admin_servers_keyboard(servers)
    )


async def show_admin_server_detail(query, server_id, notice=""):
    """Show details of a single server."""
    srv = get_server(server_id)
    if not srv:
        await query.edit_message_text(
            "سرور یافت نشد.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت", callback_data="admin_servers")]])
        )
        return
    status_icon = "✅ فعال" if srv['is_active'] else "❌ غیرفعال"
    server_type_str = "دستی (Manual)" if srv.get('type') == 'manual' else "اتوماتیک (X-UI)"
    message = (
        f"🖥️ سرور: {srv['name']}\n\n"
        f"🆔 شناسه: {srv['server_id']}\n"
        f"⚙️ نوع سرور: {server_type_str}\n"
        f"🌐 URL: {srv['url']}\n"
        f"👤 نام کاربری: {srv['username']}\n"
        f"🔌 Inbound: {srv['inbound_id']}\n"
        f"🏠 Host: {srv.get('host', '—')}\n"
        f"🚪 Port: {srv.get('port', '—')}\n"
        f"🔒 SNI: {srv.get('sni', '—')}\n"
        f"📡 Sub Port: {srv.get('sub_port', '—')}\n"
        f"📁 Sub Path: {srv.get('sub_path', '—')}\n"
        f"📊 وضعیت: {status_icon}\n"
    )
    proxy = local_dns = None
    if srv.get("type") != "manual":
        proxy = uses_proxy(srv, server_id)
        message += f"اتصال پنل: {'پروکسی' if proxy else 'مستقیم'}\n"
        if proxy and config.TELEGRAM_PROXY_URL.lower().startswith("socks5://"):
            local_dns = uses_local_dns(srv, server_id)
            message += f"🌐 DNS: {'محلی' if local_dns else 'پروکسی'}\n"
    await query.edit_message_text(
        message + notice,
        reply_markup=get_admin_server_actions_keyboard(
            server_id, proxy, srv.get("use_proxy") is not None, srv["server_ref"],
            local_dns=local_dns, custom_dns=srv.get("local_dns") is not None,
        )
    )


async def show_service_policy(query):
    """Show the current service policy values."""
    policy = get_service_policy()
    max_config_gb = policy.get("max_config_gb", 0)
    max_config_text = "نامحدود" if not max_config_gb else f"{max_config_gb:g} گیگ"
    referral_percent = policy.get("referral_commission_percent", 20)

    message = (
        "📜 تنظیمات سرویس\n\n"
        f"حداکثر حجم هر کانفیگ: {max_config_text}\n"
        f"تاریخ انقضای سراسری: {policy.get('global_expiry_date', 'نامشخص')}\n"
        f"زمان انقضای ذخیره‌شده: {policy.get('global_expiry_time_ms', 'نامشخص')}\n"
        f"پورسانت دعوت: {referral_percent:g}%\n"
    )

    await query.edit_message_text(
        message,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✏️ تغییر حداکثر حجم هر کانفیگ", callback_data="admin_service_policy_set_max_gb")],
            [InlineKeyboardButton("📅 تغییر تاریخ انقضای سراسری", callback_data="admin_service_policy_set_expiry_date")],
            [InlineKeyboardButton("🤝 تغییر پورسانت دعوت", callback_data="admin_service_policy_set_referral_percent")],
            [InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]
        ])
    )


async def prompt_service_policy_max_gb(query, context: ContextTypes.DEFAULT_TYPE):
    """Ask the admin for a new max GB value."""
    policy = get_service_policy()
    context.user_data["awaiting_service_policy_max_gb"] = True
    context.user_data.pop("awaiting_service_policy_expiry_date", None)

    max_config_gb = policy.get("max_config_gb", 0)
    max_config_text = "نامحدود" if not max_config_gb else f"{max_config_gb:g} GB"

    await query.edit_message_text(
        f"حداکثر حجم فعلی هر کانفیگ: {max_config_text}\n\n"
        "عدد جدید را به گیگابایت ارسال کنید.\n"
        "برای نامحدود کردن، عدد 0 را بفرستید.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ انصراف", callback_data="admin_service_policy")]
        ])
    )


async def prompt_service_policy_expiry_date(query, context: ContextTypes.DEFAULT_TYPE):
    """Ask the admin for a new global expiry date."""
    policy = get_service_policy()
    context.user_data["awaiting_service_policy_expiry_date"] = True
    context.user_data.pop("awaiting_service_policy_max_gb", None)

    await query.edit_message_text(
        f"تاریخ انقضای فعلی: {policy.get('global_expiry_date', 'نامشخص')}\n\n"
        "تاریخ جدید را با فرمت YYYY-MM-DD ارسال کنید.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ انصراف", callback_data="admin_service_policy")]
        ])
    )


async def prompt_service_policy_referral_percent(query, context: ContextTypes.DEFAULT_TYPE):
    """Ask the admin for a new referral commission percent."""
    policy = get_service_policy()
    context.user_data["awaiting_service_policy_referral_percent"] = True
    context.user_data.pop("awaiting_service_policy_max_gb", None)
    context.user_data.pop("awaiting_service_policy_expiry_date", None)

    referral_percent = policy.get("referral_commission_percent", 20)

    await query.edit_message_text(
        f"پورسانت فعلی دعوت: {referral_percent:g}%\n\n"
        "درصد جدید را ارسال کنید. مقدار باید بین 0 تا 100 باشد.",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ انصراف", callback_data="admin_service_policy")]
        ])
    )

async def show_buy_allow(query , data):
    """Show the admin menu"""
    if data.replace("admin_buy_allow","") == "":
        status_icon = "است ✅" if config.ALLOW_BUY else "نیست ❌"
        await query.edit_message_text(
            "فروش فعال "+status_icon+"\n\n",
            reply_markup=get_buy_allow_keyboard()
        )
    elif data.replace("admin_buy_allow_","") == "yes":
        config.ALLOW_BUY = True
        status_icon = "است ✅" if config.ALLOW_BUY else "نیست ❌"
        await query.edit_message_text(
            "فروش فعال " + status_icon + "\n\n",
            reply_markup=get_buy_allow_keyboard()
        )
    else:
        config.ALLOW_BUY = False
        status_icon = "است ✅" if config.ALLOW_BUY else "نیست ❌"
        await query.edit_message_text(
            "فروش فعال " + status_icon + "\n\n",
            reply_markup=get_buy_allow_keyboard()
        )
async def show_pending_approvals(query, context: ContextTypes.DEFAULT_TYPE = None):
    """Show all pending payment approvals"""
    # Use the database function instead of direct SQL queries
    from database import get_pending_payments

    pending_payments = get_pending_payments()


    if not pending_payments:
        await query.edit_message_text(
            "هیچ درخواست در انتظار تأییدی وجود ندارد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]
            ])
        )
        return

    # Store receipt file IDs in context.user_data if context is provided
    if context and 'receipt_file_ids' not in context.bot_data:
        context.bot_data['receipt_file_ids'] = {}

    message = "درخواست‌های در انتظار تأیید:\n\n"
    keyboard = []

    for payment in pending_payments:
        # Now 11 fields
        (payment_id, user_id, plan, first_name, username, receipt_file_id,
         payment_type, amount, plan_key, plan_gb, server_id) = payment
        user_display = f"{first_name} (@{username})" if username else f"{first_name} (بدون یوزرنیم)"
        payment_type_label = {
            'wallet_topup': "شارژ کیف پول", 'extension': "تمدید سرویس", 'gift': "هدیه",
        }.get(payment_type, "خرید سرویس")
        amount_text = _format_wallet_amount(amount)
        gb_text = _format_wallet_amount(plan_gb)
        srv = get_server(server_id) if server_id else None
        server_label = srv['name'] if srv else (server_id or "—")

        if context:
            context.bot_data['receipt_file_ids'][str(payment_id)] = receipt_file_id

        message += (
            f"🆔 {payment_id}\n"
            f"👤 کاربر: {user_display}\n"
            f"📝 نوع: {payment_type_label}\n"
            f"🖥️ سرور: {server_label}\n"
            f"📦 مورد: {plan}\n"
            f"📊 حجم: {gb_text} گیگ\n"
            f"💰 مبلغ: {_format_price_toman(amount)}\n\n"
        )

        # Add approval/rejection buttons
        keyboard.append([
            InlineKeyboardButton(f"تأیید {payment_id}", callback_data=f"approve_{payment_id}"),
            InlineKeyboardButton(f"رد {payment_id}", callback_data=f"reject_{payment_id}")
        ])

        # Add button to view receipt again with a simpler callback data
        if receipt_file_id:
            keyboard.append([
                InlineKeyboardButton(f"🧾 مشاهده رسید {payment_id}", callback_data=f"view_receipt_{payment_id}")
            ])

    keyboard.append([InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")])

    await query.edit_message_text(
        message,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def show_all_users(query):
    """Show all users with pagination."""
    import sqlite3
    import math

    page_size = 10

    # Extract page number from callback data
    # show_all_users     -> page 0
    # show_all_users:2   -> page 2
    page = int(query.data.split(":")[1]) if ":" in query.data else 0

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # Count total users
    cursor.execute("SELECT COUNT(*) FROM users")
    total_users = cursor.fetchone()[0]
    total_pages = max(1, math.ceil(total_users / page_size))

    page = max(0, min(page, total_pages - 1))

    cursor.execute('''
        SELECT u.user_id, u.first_name, u.username,
               COUNT(c.config_id), MAX(c.created_at)
        FROM users u
        LEFT JOIN configs c ON u.user_id = c.user_id
        GROUP BY u.user_id
        ORDER BY MAX(c.created_at) DESC NULLS LAST,
                 u.user_id ASC
        LIMIT ? OFFSET ?
    ''', (page_size, page * page_size))

    users = cursor.fetchall()
    conn.close()

    if not users:
        await query.edit_message_text(
            "هیچ کاربری یافت نشد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "🔙 بازگشت", callback_data="admin_menu"
                )]
            ])
        )
        return

    message = (
        "👥 لیست کاربران:\n\n"
        f"📊 تعداد کاربران: {total_users}\n"
        f"📄 صفحه {page + 1} از {total_pages}\n\n"
    )

    for user in users:
        user_id, first_name, username, config_count, last_created = user
        username_display = f"@{username}" if username else "بدون یوزرنیم"
        last_config = last_created if last_created else "ندارد"

        message += (
            f"👤 {first_name} ({username_display})\n"
            f"🆔 {user_id}\n"
            f"🔢 تعداد کانفیگ: {config_count}\n"
            f"📅 آخرین کانفیگ: {last_config}\n\n"
        )

    # Pagination
    keyboard = []
    navigation = []

    if page > 0:
        navigation.append(
            InlineKeyboardButton(
                "⬅️ قبلی",
                callback_data=f"show_all_users:{page - 1}"
            )
        )

    if page < total_pages - 1:
        navigation.append(
            InlineKeyboardButton(
                "بعدی ➡️",
                callback_data=f"show_all_users:{page + 1}"
            )
        )

    if navigation:
        keyboard.append(navigation)

    keyboard.append([
        InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")
    ])

    await query.edit_message_text(
        message,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def show_all_tickets(query):
    """Show all support tickets"""
    import sqlite3
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    cursor.execute('''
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
    LIMIT 50
    ''')

    tickets = cursor.fetchall()
    conn.close()

    if not tickets:
        await query.edit_message_text(
            "هیچ تیکتی وجود ندارد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")]
            ])
        )
        return

    keyboard = []

    for ticket in tickets:
        ticket_id, subject, status, first_name, username = ticket

        # Format subject to fit on button
        if len(subject) > 25:
            subject = subject[:22] + "..."

        # Status icon
        status_icon = "🟢" if status == 'open' else "🟡" if status == 'answered' else "🔴"

        # User info
        user_display = f"{first_name}" + (f" (@{username})" if username else "")

        keyboard.append([
            InlineKeyboardButton(
                f"{status_icon} #{ticket_id}: {subject}",
                callback_data=f"admin_view_ticket_{ticket_id}"
            )
        ])

    keyboard.append([InlineKeyboardButton("🔙 بازگشت", callback_data="admin_menu")])

    await query.edit_message_text(
        "🎫 تیکت‌های پشتیبانی:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def show_ticket_messages_admin(query, ticket_id):
    """Show messages in a ticket for admin"""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    import sqlite3

    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()

    # Get ticket info
    cursor.execute('''
    SELECT t.subject, t.status, t.user_id, u.first_name, u.username
    FROM tickets t
    JOIN users u ON t.user_id = u.user_id
    WHERE t.ticket_id = ?
    ''', (ticket_id,))

    ticket_info = cursor.fetchone()

    if not ticket_info:
        await query.edit_message_text(
            "تیکت یافت نشد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 بازگشت", callback_data="admin_tickets")]
            ])
        )
        conn.close()
        return

    subject, status, user_id, first_name, username = ticket_info

    # Get messages
    cursor.execute('''
    SELECT message, is_admin, created_at, sender_id
    FROM ticket_messages 
    WHERE ticket_id = ?
    ORDER BY created_at
    ''', (ticket_id,))

    messages = cursor.fetchall()
    conn.close()

    message_text = f"📋 تیکت #{ticket_id}\n\n"
    message_text += f"📝 موضوع: {subject}\n"
    message_text += f"👤 کاربر: {first_name}" + (f" (@{username})" if username else "") + f"\n"
    message_text += f"📊 وضعیت: {status}\n\n"
    message_text += "📨 پیام ها:\n\n"

    for msg in messages:
        text, is_admin, timestamp, sender_id = msg
        sender = "👤 پشتیبانی" if is_admin else f"👤 کاربر"
        message_text += f"{sender} ({timestamp}):\n{text}\n\n"

    keyboard = [
        [InlineKeyboardButton("✏️ پاسخ به تیکت", callback_data=f"support_reply_{ticket_id}")],
        [InlineKeyboardButton("🔙 بازگشت به تیکت‌ها", callback_data="admin_tickets")],
        [InlineKeyboardButton("🔙 بازگشت به منوی ادمین", callback_data="admin_menu")]
    ]

    if status != "closed":
        keyboard.insert(1, [InlineKeyboardButton("🔒 بستن تیکت", callback_data=f"support_close_{ticket_id}")])

    await query.edit_message_text(
        message_text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def send_broadcast_message(message, context):
    """Send a broadcast message to all users"""
    users = get_all_users()

    success = 0
    failed = 0

    for user_id in users:
        try:
            await context.bot.send_message(
                chat_id=user_id,
                text=f"📢 اطلاعیه مهم:\n\n{message}"
            )
            success += 1
        except Exception as e:
            logger.error(f"Error sending broadcast to {user_id}: {e}")
            failed += 1

    return success, failed


async def handle_support_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle text messages for support tickets, admin inputs, and text receipts"""
    user_id = update.effective_user.id
    message_text = update.message.text

    if user_id in ADMIN_IDS and context.user_data.get('plan_form'):
        form = context.user_data['plan_form']
        plan = form['plan']
        kind = form['kind']
        parts = [part.strip() for part in message_text.split('|')]
        try:
            if kind == 'gift':
                name, gb_raw, expiry_raw = parts
                price = 0
            else:
                name, gb_raw, price_raw, expiry_raw = parts
                price = float(price_raw)
            gb = float(gb_raw)
            if not name or len(name) > 80 or not math.isfinite(gb) or gb <= 0 or not math.isfinite(price) or price < 0:
                raise ValueError
            expiry_rule = parse_plan_expiry(expiry_raw)
            plan_expiry_ms(expiry_rule, {})
        except ValueError:
            await update.message.reply_text(
                "فرمت یا مقدار نامعتبر است. حجم باید مثبت و تاریخ انقضا در آینده باشد.",
                reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 لغو", callback_data="admin_plans")]]),
            )
            return

        if plan:
            if not update_vpn_plan(plan['plan_id'], name, gb, price, expiry_rule):
                context.user_data.pop('plan_form', None)
                await update.message.reply_text("پلن دیگر وجود ندارد.")
                return
            result = "پلن به‌روزرسانی شد."
        else:
            save_vpn_plan(name, gb, price, kind=kind, expiry_rule=expiry_rule)
            result = "پلن ایجاد شد. برای فعال‌سازی، به مدیریت سرور و بخش پلن‌های همان سرور بروید."
        context.user_data.pop('plan_form', None)
        await update.message.reply_text(
            result,
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🖥️ مدیریت سرورها", callback_data="admin_servers")],
                [InlineKeyboardButton("🔙 فهرست پلن‌ها", callback_data="admin_plans")],
            ]),
        )
        return

    # 1. Catch Text Receipts (Transaction IDs or payment links)
    if context.user_data.get('awaiting_wallet_topup_receipt') or (
            context.user_data.get('awaiting_direct_receipt') and context.user_data.get('pending_order')):
        await process_receipt_submission(update, context, text_data=message_text)
        return

    # 2. Existing topup amount logic
    if context.user_data.get("awaiting_atlas_amount"):
        value = message_text.strip().replace(",", "").replace("٬", "")
        if update.message.chat_id != user_id:
            await update.message.reply_text("لطفاً از گفت‌وگوی خصوصی با ربات استفاده کنید.")
            return
        if not value.isdecimal() or len(value) > 7 or not atlaspay.eligible(int(value)):
            await update.message.reply_text("مبلغ باید بین ۵۰٬۰۰۰ و ۲٬۰۰۰٬۰۰۰ تومان باشد.")
            return
        order = _build_order("wallet_topup", "شارژ کیف پول", 0, int(value), "wallet_menu", plan_key="wallet_topup")
        await start_atlas_checkout(user_id, context, order, update.message.reply_text)
        return

    if context.user_data.get('awaiting_wallet_topup_amount'):
        try:
            wallet_amount = float(message_text.strip())
            if wallet_amount <= 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text("مبلغ نامعتبر است. لطفاً یک عدد بزرگتر از صفر ارسال کنید.")
            return

        cards = telegram_payment_cards()
        if not cards:
            _clear_payment_context(context)
            await update.message.reply_text("شارژ با کارت فعلاً در دسترس نیست.", reply_markup=get_wallet_keyboard())
            return
        prompt = await update.message.reply_text(
            f"مبلغ {_format_wallet_amount(wallet_amount)} ثبت شد.\n"
            "اکنون تصویر فیش پرداخت یا شماره پیگیری/رسید متنی را ارسال کنید.\n"
            f"{get_payment_msg(cards)}",
            reply_markup=_cancel_payment_keyboard()
        )
        context.user_data.pop('awaiting_wallet_topup_amount', None)
        context.user_data['wallet_topup_amount'] = wallet_amount
        context.user_data['awaiting_wallet_topup_receipt'] = True
        context.user_data['receipt_message'] = (prompt.chat_id, prompt.message_id)
        return

    # Admin providing manual config for manual servers
    if user_id in ADMIN_IDS and context.user_data.get('awaiting_manual_config'):
        manual_data = context.user_data['awaiting_manual_config']
        config_text = message_text.strip()

        payment_id = manual_data['payment_id']
        p_record = get_payment_record(payment_id)
        if not p_record or p_record['status'] != 'pending':
            context.user_data.pop('awaiting_manual_config', None)
            await update.message.reply_text("این درخواست قبلاً پردازش شده است.")
            return
        target_user_id = p_record['user_id']
        plan_gb = float(p_record['plan_gb'] or _parse_plan_gb(p_record['plan']))
        server_id = manual_data['server_id']
        server = get_server(server_id)
        if not server or server['type'] != 'manual':
            context.user_data.pop('awaiting_manual_config', None)
            await update.message.reply_text("تنظیمات سرور تغییر کرده است. درخواست را دوباره بررسی کنید.")
            return
        is_extension = p_record['payment_type'] == 'extension'
        expiry_ms = manual_data['expiry_ms']
        if expiry_ms <= int(time.time() * 1000) or not config_text:
            await update.message.reply_text("متن کانفیگ خالی است یا تاریخ اعتبار گذشته است.")
            return

        client_id = str(uuid.uuid4())
        email = f"u{target_user_id}_{random_suffix()}@manual"
        if not fulfill_manual_payment(
            payment_id, server_id, email, client_id, expiry_ms, plan_gb, manual_data['current_expiry_ms']
        ):
            context.user_data.pop('awaiting_manual_config', None)
            await update.message.reply_text("درخواست تکمیل نشد. وضعیت درخواست و سرویس را بررسی کنید.")
            return

        context.user_data.pop('awaiting_manual_config', None)
        amount = float(p_record['amount'] or 0)
        if not is_extension and amount > 0:
            credited, referrer_id, commission = credit_referral_bonus_if_first_service_purchase(target_user_id, amount)
            if credited and referrer_id:
                try:
                    await context.bot.send_message(
                        chat_id=referrer_id,
                        text=f"🎉 {_format_price_toman(commission)} از اولین خرید کاربر دعوت‌شده به کیف پول شما اضافه شد.",
                    )
                except Exception:
                    logger.exception("Could not notify referrer about request %s", payment_id)

        title = {
            'gift': "🎁 هدیه شما آماده شد!",
            'extension': "✅ درخواست تمدید شما تأیید شد!",
        }.get(p_record['payment_type'], "✅ پرداخت شما تأیید شد!")
        try:
            await context.bot.send_message(chat_id=target_user_id, text=f"{title}\n\n{config_text}")
            admin_result = f"درخواست تأیید شد و اطلاعات سرویس برای کاربر {target_user_id} ارسال شد."
        except Exception:
            logger.exception("Could not deliver manual request %s", payment_id)
            admin_result = f"درخواست تأیید شد. ارسال پیام به کاربر {target_user_id} ناموفق بود."
        await update.message.reply_text(
            admin_result,
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("🔙 بازگشت به لیست", callback_data="admin_pending")]]),
        )
        return
    # Admin send message to specific user flow
    if user_id in ADMIN_IDS and context.user_data.get('awaiting_admin_msg_user'):
        try:
            # We use split('|', 1) so if the message itself contains '|', it won't break
            parts = message_text.strip().split('|', 1)
            if len(parts) != 2:
                raise ValueError("فرمت اشتباه است")

            target_user_id = int(parts[0].strip())
            msg_content = parts[1].strip()

            # Try to send the message to the user
            await context.bot.send_message(
                chat_id=target_user_id,
                text=f"✉️ **پیام از طرف مدیریت:**\n\n{msg_content}",
                parse_mode="Markdown"
            )

            # Confirm success to the admin
            await update.message.reply_text(
                f"✅ پیام با موفقیت به کاربر `{target_user_id}` ارسال شد.",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("بازگشت به پنل", callback_data="admin_menu")]])
            )

        except ValueError:
            await update.message.reply_text(
                "❌ فرمت نامعتبر. لطفاً دقیقاً به صورت `user_id|متن پیام` ارسال کنید.",
                parse_mode="Markdown"
            )
        except Exception as e:
            logger.error(f"Failed to send message to user {target_user_id}: {e}")
            await update.message.reply_text(
                f"❌ خطا در ارسال پیام. ممکن است کاربر ربات را مسدود (Block) کرده باشد یا آیدی اشتباه باشد.\nخطا: `{str(e)}`",
                parse_mode="Markdown",
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton("بازگشت به پنل", callback_data="admin_menu")]])
            )

        del context.user_data['awaiting_admin_msg_user']
        return
    # Admin Add Payment Card Flow
    if user_id in ADMIN_IDS and context.user_data.get('awaiting_payment_card_add'):
        try:
            parts = message_text.strip().split('|')
            if len(parts) != 2:
                raise ValueError
            add_payment_card(parts[0].strip(), parts[1].strip())
            del context.user_data['awaiting_payment_card_add']
            await update.message.reply_text("✅ شماره کارت با موفقیت اضافه شد.", reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("بازگشت به کارت‌ها", callback_data="admin_cards")]]))
        except ValueError:
            await update.message.reply_text("❌ فرمت نامعتبر. لطفاً دقیقاً به صورت `شماره‌کارت|نام` ارسال کنید.",
                                            parse_mode="Markdown")
        return
    # Admin server create flow
    if user_id in ADMIN_IDS and context.user_data.get('awaiting_server_create'):
        server_id = message_text.strip()

        # Basic validation for English ID without spaces
        if " " in server_id or "|" in server_id:
            await update.message.reply_text("شناسه نامعتبر است. از فاصله یا کاراکترهای غیرمجاز استفاده نکنید.")
            return

        # Check if server ID already exists
        if get_server(server_id):
            await update.message.reply_text("این شناسه از قبل وجود دارد. لطفاً شناسه دیگری ارسال کنید.")
            return

        # Save placeholder stub for the server
        save_server(
            server_id=server_id,
            name=f"Server {server_id}",
            url="http://panel.example.com",
            username="admin",
            password="password",
            inbound_id=1,
            host="",
            port=443,
            sni="",
            vless_text="",
            sub_port=0,
            sub_path="sub",
            is_active=False  # Keep inactive until admin finishes setting it up
        )
        del context.user_data['awaiting_server_create']

        await update.message.reply_text(
            f"✅ سرور موقت با شناسه `{server_id}` ایجاد شد.\n\n"
            "لطفاً اکنون اطلاعات اصلی سرور (آدرس پنل، نام کاربری، رمز و...) را از طریق دکمه زیر تکمیل کنید:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("ویرایش اطلاعات سرور",
                                      callback_data=f"admin_server_edit_fields_{server_id}")],
                [InlineKeyboardButton("بازگشت به لیست سرورها", callback_data="admin_servers")]
            ])
        )
        return

    if user_id in ADMIN_IDS and context.user_data.get('awaiting_server_field_edit'):
        edit_info = context.user_data['awaiting_server_field_edit']
        server_id = edit_info['server_id']
        field = edit_info['field']
        new_value_text = message_text.strip()

        srv = get_server(server_id)
        if not srv:
            await update.message.reply_text("خطا: سرور یافت نشد.")
            del context.user_data['awaiting_server_field_edit']
            return

        # Convert numeric types if necessary
        new_val = new_value_text
        try:
            if field in ['inbound_id', 'port', 'sub_port']:
                new_val = int(new_value_text)
        except ValueError:
            await update.message.reply_text("خطا: این فیلد باید عدد باشد.")
            return

        # Update the specific field
        srv[field] = new_val

        # Save back to database
        save_server(
            server_id=srv['server_id'],
            name=srv['name'],
            url=srv['url'],
            username=srv['username'],
            password=srv['password'],
            inbound_id=srv['inbound_id'],
            host=srv.get('host', ''),
            port=srv.get('port', 443),
            sni=srv.get('sni', ''),
            vless_text=srv.get('vless_text', ''),
            sub_port=srv.get('sub_port', 0),
            sub_path=srv.get('sub_path', 'sub'),
            is_active=srv.get('is_active', True),
            sort_order=srv.get('sort_order', 0)
        )

        del context.user_data['awaiting_server_field_edit']
        await update.message.reply_text(
            f"✅ مقدار فیلد `{field}` در سرور {server_id} با موفقیت به‌روزرسانی شد.",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("مشاهده سرور", callback_data=f"admin_server_edit_{server_id}")]])
        )
        return

    # Admin charge wallet flow
    if user_id in ADMIN_IDS and context.user_data.get('awaiting_user_wallet_charge'):
        try:
            parts = message_text.strip().split('|')
            if len(parts) != 2:
                raise ValueError("فرمت اشتباه است")
            target_user_id = int(parts[0].strip())
            amount = float(parts[1].strip())

            success, new_balance = adjust_wallet_balance(target_user_id, amount)
            if success:
                await update.message.reply_text(
                    f"✅ کیف پول کاربر `{target_user_id}` با موفقیت مبلغ `{_format_wallet_amount(amount)}` شارژ شد.\nموجودی جدید: `{_format_wallet_amount(new_balance)}`",
                    parse_mode="Markdown",
                    reply_markup=InlineKeyboardMarkup(
                        [[InlineKeyboardButton("بازگشت به پنل", callback_data="admin_menu")]])
                )
                try:
                    await context.bot.send_message(
                        chat_id=target_user_id,
                        text=f"💰 کیف پول شما از طرف ادمین مبلغ {_format_wallet_amount(amount)} شارژ شد.\nموجودی فعلی: {_format_wallet_amount(new_balance)}"
                    )
                except Exception as e:
                    logger.error(f"Failed to notify user {target_user_id} about wallet charge: {e}")
            else:
                await update.message.reply_text("❌ خطا در شارژ کیف پول. (احتمالاً کاربر در دیتابیس وجود ندارد)")
        except Exception as e:
            await update.message.reply_text("❌ فرمت نامعتبر. لطفاً دقیقاً به صورت `user_id|amount` ارسال کنید.",
                                            parse_mode="Markdown")

        del context.user_data['awaiting_user_wallet_charge']
        return

    # Admin assign config flow (Target User ID Step)
    if user_id in ADMIN_IDS and context.user_data.get('awaiting_admin_assign_userid'):
        target_uid = message_text.strip()
        if not target_uid.isdigit():
            await update.message.reply_text("❌ آیدی باید عدد باشد.")
            return

        context.user_data['admin_assign_target_uid'] = int(target_uid)
        del context.user_data['awaiting_admin_assign_userid']

        servers = get_active_servers()
        if not servers:
            await update.message.reply_text("هیچ سرور فعالی یافت نشد.")
            return

        keyboard = []
        for srv in servers:
            keyboard.append([InlineKeyboardButton(f"🌍 {srv[1]}", callback_data=f"admin_assign_srv_{srv[0]}")])
        keyboard.append([InlineKeyboardButton("🔙 لغو", callback_data="admin_menu")])

        await update.message.reply_text(
            f"کاربر `{target_uid}` انتخاب شد.\nلطفاً سروری که می‌خواهید کانفیگ روی آن ساخته شود را انتخاب کنید:",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return
    if user_id in ADMIN_IDS and context.user_data.get("awaiting_service_policy_max_gb"):
        try:
            max_config_gb = float(message_text.strip())
            if max_config_gb < 0:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "عدد نامعتبر است. لطفاً یک عدد غیرمنفی برای حداکثر حجم ارسال کنید."
            )
            return

        update_app_settings(max_config_gb=max_config_gb)
        del context.user_data["awaiting_service_policy_max_gb"]
        await update.message.reply_text("حداکثر حجم هر کانفیگ با موفقیت به‌روزرسانی شد.")
        return

    if user_id in ADMIN_IDS and context.user_data.get("awaiting_service_policy_expiry_date"):
        try:
            datetime.strptime(message_text.strip(), "%Y-%m-%d")
        except ValueError:
            await update.message.reply_text(
                "فرمت تاریخ نامعتبر است. لطفاً تاریخ را با فرمت YYYY-MM-DD ارسال کنید."
            )
            return

        update_app_settings(global_expiry_date=message_text.strip())
        del context.user_data["awaiting_service_policy_expiry_date"]
        await update.message.reply_text("تاریخ انقضای سراسری با موفقیت به‌روزرسانی شد.")
        return

    if user_id in ADMIN_IDS and context.user_data.get("awaiting_service_policy_referral_percent"):
        try:
            referral_percent = float(message_text.strip())
            if referral_percent < 0 or referral_percent > 100:
                raise ValueError
        except ValueError:
            await update.message.reply_text(
                "درصد نامعتبر است. لطفاً یک عدد بین 0 تا 100 ارسال کنید."
            )
            return

        update_app_settings(referral_commission_percent=referral_percent)
        del context.user_data["awaiting_service_policy_referral_percent"]
        await update.message.reply_text("پورسانت دعوت با موفقیت به‌روزرسانی شد.")
        return

    # Check if admin is sending a broadcast message
    if user_id in ADMIN_IDS and context.user_data.get('awaiting_broadcast'):
        del context.user_data['awaiting_broadcast']

        # Send broadcast message to all users
        success, failed = await send_broadcast_message(message_text, context)

        # Notify admin about broadcast result
        await update.message.reply_text(
            f"📢 اطلاعیه به {success} کاربر ارسال شد.\n"
            f"ارسال به {failed} کاربر ناموفق بود."
        )
        return

    # Creating a new ticket
    if 'creating_ticket' in context.user_data:
        # Create new ticket
        ticket_id = create_ticket(user_id, message_text)

        # Add first message as the ticket subject
        add_ticket_message(ticket_id, user_id, message_text, False)

        # Clear the creating_ticket flag
        del context.user_data['creating_ticket']

        # Notify user
        await update.message.reply_text(
            f"✅ تیکت شما با شماره #{ticket_id} ایجاد شد.\n\n"
            "پشتیبانی به زودی پاسخ خواهد داد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📨 مشاهده تیکت", callback_data=f"support_ticket_{ticket_id}")]
            ])
        )

        # Notify admins
        for admin_id in ADMIN_IDS:
            try:
                await context.bot.send_message(
                    chat_id=admin_id,
                    text=f"📩 تیکت جدید #{ticket_id}\n"
                         f"👤 کاربر: {update.effective_user.full_name}\n"
                         f"📝 موضوع: {message_text}",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("✏️ پاسخ به تیکت", callback_data=f"support_reply_{ticket_id}")],
                        [InlineKeyboardButton("📋 مشاهده تیکت", callback_data=f"admin_view_ticket_{ticket_id}")]
                    ])
                )
            except Exception as e:
                logger.error(f"Error notifying admin: {e}")

    # Replying to a ticket
    elif 'replying_to' in context.user_data:
        ticket_id = context.user_data['replying_to']
        is_admin = user_id in ADMIN_IDS

        # Add the message to the ticket
        add_ticket_message(ticket_id, user_id, message_text, is_admin)

        # Update ticket status if admin replied
        if is_admin:
            update_ticket_status(ticket_id, 'answered')
        else:
            update_ticket_status(ticket_id, 'open')

        # Get ticket owner for notifications
        import sqlite3
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute('SELECT user_id FROM tickets WHERE ticket_id = ?', (ticket_id,))
        ticket_owner_id = cursor.fetchone()[0]
        conn.close()

        del context.user_data['replying_to']

        # Notify the other party
        if is_admin and ticket_owner_id != user_id:
            try:
                await context.bot.send_message(
                    chat_id=ticket_owner_id,
                    text=f"📬 پاسخ جدید به تیکت شما #{ticket_id}\n\n"
                         f"{message_text}\n\n",
                    reply_markup=InlineKeyboardMarkup([
                        [InlineKeyboardButton("📋 مشاهده تیکت", callback_data=f"support_ticket_{ticket_id}")]
                    ])
                )
            except Exception as e:
                logger.error(f"Error notifying ticket owner: {e}")
        elif not is_admin:
            for admin_id in ADMIN_IDS:
                try:
                    await context.bot.send_message(
                        chat_id=admin_id,
                        text=f"📬 پاسخ کاربر به تیکت #{ticket_id}\n\n"
                             f"{message_text}\n\n",
                        reply_markup=InlineKeyboardMarkup([
                            [InlineKeyboardButton("✏️ پاسخ", callback_data=f"support_reply_{ticket_id}")],
                            [InlineKeyboardButton("📋 مشاهده تیکت", callback_data=f"admin_view_ticket_{ticket_id}")]
                        ])
                    )
                except Exception as e:
                    logger.error(f"Error notifying admin: {e}")

        await update.message.reply_text(
            "✅ پاسخ شما ارسال شد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("📨 بازگشت به تیکت", callback_data=f"support_ticket_{ticket_id}")]
            ])
        )
async def create_new_ticket(query, context: ContextTypes.DEFAULT_TYPE):
    context.user_data['creating_ticket'] = True
    await query.edit_message_text(
        "لطفا موضوع تیکت خود را ارسال کنید:",
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("❌ انصراف", callback_data="support")]
        ])
    )
async def show_user_tickets(query, user_id):
    """Show all tickets for a user"""
    # Get formatted user tickets from database
    formatted_tickets = get_formatted_user_tickets(user_id)

    # Handle case when user has no tickets
    if not formatted_tickets:
        keyboard = [[InlineKeyboardButton("🔙 بازگشت", callback_data="support")]]
        await query.edit_message_text(
            "شما هیچ تیکتی ندارید.",
            reply_markup=InlineKeyboardMarkup(keyboard)
        )
        return

    # Build keyboard with status icons and truncated subjects
    keyboard = []
    for ticket in formatted_tickets:
        keyboard.append([
            InlineKeyboardButton(
                f"{ticket['status_icon']} #{ticket['id']}: {ticket['display_subject']}",
                callback_data=f"support_ticket_{ticket['id']}"
            )
        ])

    # Add back button
    keyboard.append([InlineKeyboardButton("🔙 بازگشت", callback_data="support")])

    # Show the tickets list
    await query.edit_message_text(
        "تیکت های شما:",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
async def show_ticket_messages(query, ticket_id, user_id):
    """Show messages in a ticket for user"""
    # Get ticket conversation from database
    ticket_data = get_ticket_conversation(ticket_id, user_id, ADMIN_IDS)

    if not ticket_data['access']:
        await query.answer("دسترسی denied.")
        return

    if 'error' in ticket_data and not ticket_data.get('ticket_info'):
        await query.edit_message_text(
            "تیکت یافت نشد.",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("🔙 بازگشت", callback_data="support_my_tickets")]
            ])
        )
        return

    # Use the formatted message text from the database function
    message_text = ticket_data['formatted_text']
    status = ticket_data['status']

    # Create keyboard
    keyboard = [
        [InlineKeyboardButton("✏️ پاسخ", callback_data=f"support_reply_{ticket_id}")],
        [InlineKeyboardButton("🔙 بازگشت", callback_data="support_my_tickets")]
    ]

    if status != 'closed':
        keyboard.insert(1, [InlineKeyboardButton("🔒 بستن تیکت", callback_data=f"support_close_{ticket_id}")])

    await query.edit_message_text(
        message_text,
        reply_markup=InlineKeyboardMarkup(keyboard)
    )
async def close_user_ticket(query, ticket_id, user_id):
    """Close a ticket and show updated ticket view"""
    # Check access permission
    has_access, ticket_owner_id = verify_ticket_access(ticket_id, user_id, ADMIN_IDS)
    if not has_access:
        await query.answer("دسترسی رد شد.")
        return

    # Close the ticket in database
    close_ticket(ticket_id)
    await query.answer("تیکت بسته شد.")

    # Show updated ticket view
    if user_id in ADMIN_IDS:
        await show_ticket_messages_admin(query, ticket_id)
    else:
        await show_ticket_messages(query, ticket_id, user_id)


# Support system handlers
async def handle_support_callback(query, data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Handle support system callbacks"""
    if data == "support_new":
        await create_new_ticket(query, context)
    elif data == "support_my_tickets":
        await show_user_tickets(query, user_id)
    elif data.startswith("support_ticket_"):
        ticket_id = int(data.split("_")[2])
        await show_ticket_messages(query, ticket_id, user_id)
    elif data.startswith("support_reply_"):
        ticket_id = int(data.split("_")[2])
        context.user_data['replying_to'] = ticket_id
        await query.edit_message_text(
            "لطفا پیام پاسخ خود را ارسال کنید:",
            reply_markup=InlineKeyboardMarkup([
                [InlineKeyboardButton("❌ انصراف", callback_data=f"support_ticket_{ticket_id}")]
            ])
        )
    elif data.startswith("support_close_"):
        ticket_id = int(data.split("_")[2])
        await close_user_ticket(query, ticket_id, user_id)

async def handle_admin_decision(query, data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Handle admin decisions on payment approvals/rejections"""
    if user_id not in ADMIN_IDS:
        await query.answer("دسترسی رد شد.")
        return

    if data.startswith("approve_"):
        payment_id = int(data[8:])
        await approve_payment(query, payment_id, context)
    elif data.startswith("reject_"):
        payment_id = int(data[7:])
        await reject_payment(query, payment_id, context)

async def approve_payment(query, payment_id, context: ContextTypes.DEFAULT_TYPE):
    """Approve a payment and create/extend VPN configuration on the correct server."""
    payment_record = get_payment_record(payment_id)

    if not payment_record or payment_record['status'] != 'pending':
        await query.answer("پرداخت یافت نشد یا قبلاً پردازش شده است.")
        return

    user_id = payment_record['user_id']
    plan_name = payment_record['plan']
    payment_type = payment_record['payment_type'] or 'service'
    payment_amount = float(payment_record['amount'] or 0)
    plan_gb = float(payment_record['plan_gb'] or 0)
    if plan_gb <= 0:
        plan_gb = _parse_plan_gb(plan_name)
    policy = get_service_policy()

    # Resolve server_id
    server_id = payment_record['server_id'] if 'server_id' in payment_record.keys() else None
    if not server_id:
        # Fall back to first active server
        servers = get_active_servers()
        server_id = servers[0][0] if servers else None

    if payment_type == 'wallet_topup':
        success, new_balance = adjust_wallet_balance(user_id, payment_amount)
        if not success:
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=f"خطا در شارژ کیف پول کاربر {user_id}",
                reply_markup=get_admin_menu_keyboard(),
            )
            return

        update_payment_status(payment_id, 'approved')
        await context.bot.send_message(
            chat_id=user_id,
            text=(
                f"✅ کیف پول شما شارژ شد.\n\n"
                f"مبلغ شارژ: {_format_wallet_amount(payment_amount)}\n"
                f"موجودی جدید: {_format_wallet_amount(new_balance)}"
            ),
            reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
        )
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"کیف پول کاربر {user_id} با موفقیت شارژ شد.",
        )
        return

    if not server_id:
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"❌ هیچ سروری برای پردازش این پرداخت یافت نشد.",
        )
        return
    srv = get_server(server_id)
    if not srv:
        await context.bot.send_message(chat_id=query.message.chat_id, text="سرور این درخواست یافت نشد.")
        return
    is_manual = srv and srv.get('type') == 'manual'
    expiry_rule = payment_record['expiry_rule']

    if is_manual:
        current_expiry = 0
        if payment_type == 'extension':
            current_expiry = get_manual_config_expiry(payment_record['target_email'], user_id, server_id)
            if current_expiry is None:
                await query.edit_message_text("سرویس مربوط به این تمدید یافت نشد.")
                return
        try:
            expiry_time = plan_expiry_ms(expiry_rule, policy, current_expiry_ms=current_expiry)
        except ValueError as exc:
            await query.edit_message_text(str(exc))
            return
        context.user_data['awaiting_manual_config'] = {
            'payment_id': payment_id,
            'server_id': server_id,
            'expiry_ms': expiry_time,
            'current_expiry_ms': current_expiry,
        }
        displayed_expiry = datetime.fromtimestamp(expiry_time / 1000).strftime("%Y-%m-%d %H:%M")
        await query.edit_message_text(
            f"⚙️ درخواست سرور دستی\nحجم: {plan_gb:g} گیگ | انقضا: {displayed_expiry}\n\n"
            "سرویس را با این شرایط تنظیم کنید و لینک کانفیگ یا پیام تمدید را بفرستید.",
            reply_markup=InlineKeyboardMarkup([[InlineKeyboardButton("❌ لغو ارسال", callback_data="admin_pending")]])
        )
        return

    if payment_type == 'gift':
        await query.edit_message_text("این هدیه برای تحویل دستی ثبت شده است.")
        return

    try:
        message = await deliver_paid_service(payment_record, server_id, context)
        await context.bot.send_message(chat_id=query.message.chat_id, text=message)
    except Exception as e:
        logger.error(f"Error approving payment: {str(e)}")
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"خطا در پردازش پرداخت: {str(e)}",
            reply_markup=get_admin_menu_keyboard(),
        )


async def deliver_paid_service(payment_record, server_id, context):
    """Provision an approved automatic order from its stored snapshot."""
    payment_id = payment_record["payment_id"]
    user_id = payment_record["user_id"]
    username = payment_record["username"]
    payment_type = payment_record["payment_type"]
    payment_amount = float(payment_record["amount"] or 0)
    plan_gb = float(payment_record["plan_gb"] or _parse_plan_gb(payment_record["plan"]))
    expiry_rule = payment_record["expiry_rule"]
    policy = get_service_policy()
    is_extension = payment_type == 'extension'
    extension_email = payment_record['target_email']
    extension_client_id = payment_record['target_client_id']

    if is_extension and (not extension_email or not extension_client_id):
        raise Exception("اطلاعات سرویس برای تمدید ناقص است")
    if is_extension:
        status = get_client_status(server_id, extension_email)
        if not status:
            raise Exception("خطا در دریافت اطلاعات سرویس فعلی")
        if policy['max_config_gb'] > 0 and status['total_gb'] + plan_gb > policy['max_config_gb']:
            raise Exception(f"تمدید از محدودیت {policy['max_config_gb']} گیگابایت بیشتر می‌شود")
        expiry_time = plan_expiry_ms(expiry_rule, policy, current_expiry_ms=status.get('expiry_time_ms') or 0)
        success, error_msg = extend_client(server_id, extension_email, extension_client_id, plan_gb, expiry_time)
        if not success:
            raise Exception(f"خطا در تمدید سرویس: {error_msg}")
        if not update_config_total_gb(extension_email, user_id, plan_gb):
            raise RuntimeError("خطا در ذخیره‌سازی تمدید سرویس")
        update_payment_status(payment_id, 'approved')
        vless_link = generate_vless_link(extension_client_id, extension_email, server_id)
        sub_link = generate_sub_link(status['subId'], server_id) if status.get('subId') else ''
        await context.bot.send_message(
            chat_id=user_id,
            text=f"✅ درخواست تمدید شما تأیید شد!\n\n"
                 f"حجم {plan_gb} گیگابایت به سرویس شما اضافه شد\n\n"
                 f"🔗 لینک کانفیگ شما:\n`{vless_link}`\n"
                 + (f"🔗 لینک سابسکریپشن شما:\n`{sub_link}`" if sub_link else ""),
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
        )
        return f"تمدید سرویس {extension_email} با {plan_gb} گیگابایت تأیید شد."
    else:
        if policy['max_config_gb'] > 0 and plan_gb > policy['max_config_gb']:
            raise Exception(f"پلن از محدودیت {policy['max_config_gb']} گیگابایت بیشتر است")
        suffix = random_suffix()
        user_identifier = username if username else str(user_id)
        email = f"{user_identifier}_{suffix}@vpn"
        if len(email) > 50:
            email = f"u{user_id}_{suffix}@vpn"
        total_bytes = int(round(plan_gb * (1024 ** 3)))
        expiry_time = plan_expiry_ms(expiry_rule, policy)
        client_id, error = create_client(server_id, email, total_bytes, expiry_time)
        if error:
            raise Exception(f"خطا در ایجاد کانفیگ: {error}")
        save_new_config(user_id, email, client_id, plan_gb, server_id=server_id)
        referral_applied, referrer_user_id, commission_amount = \
            credit_referral_bonus_if_first_service_purchase(user_id, payment_amount)
        update_payment_status(payment_id, 'approved')
        vless_link = generate_vless_link(client_id, email, server_id)
        await context.bot.send_message(
            chat_id=user_id,
            text=f"✅ پرداخت شما تأیید شد!\n\n"
                 f"🔗 لینک کانفیگ:\n`{vless_link}`",
            parse_mode="Markdown",
            reply_markup=InlineKeyboardMarkup(get_back_to_main_button())
        )
        if referral_applied and referrer_user_id:
            try:
                await context.bot.send_message(
                    chat_id=referrer_user_id,
                    text=(
                        f"🎉 دعوت شما باعث اولین خرید یک عضو جدید شد.\n"
                        f"{_format_price_toman(commission_amount)} به کیف پول شما اضافه شد."
                    )
                )
            except Exception:
                logger.exception("Failed to notify referrer %s", referrer_user_id)
        return f"پرداخت {payment_id} تأیید شد و کانفیگ برای کاربر ارسال شد."


async def reject_payment(query, payment_id, context: ContextTypes.DEFAULT_TYPE):
    """Reject a payment and notify the user"""
    try:
        # Get user ID and plan information associated with the payment
        payment_record = get_payment_record(payment_id)

        if not payment_record or payment_record['status'] != 'pending':
            await query.answer("پرداخت یافت نشد یا قبلاً پردازش شده است.")
            return

        user_id = payment_record['user_id']
        plan_name = payment_record['plan']
        payment_type = payment_record['payment_type'] or 'service'
        amount = float(payment_record['amount'] or 0)
        is_extension = payment_type == 'extension'
        is_wallet_topup = payment_type == 'wallet_topup'
        extension_email = payment_record['target_email']

        # Update payment status to rejected
        if payment_type == 'gift':
            if not reject_gift_request(payment_id):
                return
        else:
            update_payment_status(payment_id, 'rejected')

        # Notify user about the rejection with details
        try:
            # Customize message based on request type
            if payment_type == 'gift':
                message = f"درخواست هدیه شما رد شد. شناسه درخواست: {payment_id}"
            elif is_wallet_topup:
                message = (f"❌ فیش پرداخت شما برای شارژ کیف پول رد شد.\n\n"
                         f"مبلغ: {_format_wallet_amount(amount)}\n"
                         f"شناسه پرداخت: {payment_id}\n"
                         f"اگر فکر می‌کنید این اشتباه است، لطفاً با ایجاد یک تیکت پشتیبانی با ما تماس بگیرید.")
            elif is_extension:
                message = (f"❌ فیش پرداخت شما برای تمدید سرویس {plan_name} رد شد.\n\n"
                         f"سرویس: {extension_email}\n"
                         f"شناسه پرداخت: {payment_id}\n"
                         f"اگر فکر می‌کنید این اشتباه است یا سوالی دارید، "
                         f"لطفاً با ایجاد یک تیکت پشتیبانی با ما تماس بگیرید.")
            else:
                message = (f"❌ فیش پرداخت شما برای پلن {plan_name} رد شد.\n\n"
                         f"شناسه پرداخت: {payment_id}\n"
                         f"اگر فکر می‌کنید این اشتباه است یا سوالی دارید، "
                         f"لطفاً با ایجاد یک تیکت پشتیبانی با ما تماس بگیرید.")

            await context.bot.send_message(
                chat_id=user_id,
                text=message,
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("🎫 ایجاد تیکت پشتیبانی", callback_data="support_new")]
                ])
            )

            # Log successful notification
            logger.info(f"User {user_id} notified about rejected payment {payment_id}")

            # Confirm rejection to admin with notification status
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=f"پرداخت {payment_id} رد شد و کاربر با موفقیت مطلع شد."
            )

        except Exception as e:
            logger.error(f"Error notifying user {user_id} about rejected payment: {e}")

            # Inform admin about failed notification
            await context.bot.send_message(
                chat_id=query.message.chat_id,
                text=f"پرداخت {payment_id} رد شد اما اعلان به کاربر با خطا مواجه شد: {str(e)}"
                ,reply_markup=get_admin_menu_keyboard()
            )

    except Exception as e:
        logger.error(f"Error rejecting payment {payment_id}: {e}")

        # Notify admin about the error
        await context.bot.send_message(
            chat_id=query.message.chat_id,
            text=f"خطا در رد پرداخت {payment_id}: {str(e)}",
            reply_markup=get_admin_menu_keyboard(),
        )

async def handle_view_receipt(query, data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Handle the view receipt button click to show the receipt image or text to admin"""
    if user_id not in ADMIN_IDS:
        await query.answer("دسترسی رد شد.")
        return

    try:
        # Extract payment ID from callback data
        payment_id = int(data.split('_')[2])

        # Get receipt file ID from database
        import sqlite3
        conn = sqlite3.connect(DB_FILE)
        cursor = conn.cursor()
        cursor.execute('SELECT receipt_file_id FROM payments WHERE payment_id = ?', (payment_id,))
        result = cursor.fetchone()
        conn.close()

        if not result or not result[0]:
            await query.answer("رسید یافت نشد!")
            return

        file_id = result[0]

        if file_id.startswith("text:"):
            text_content = file_id[5:]
            await context.bot.send_message(
                chat_id=user_id,
                text=f"🧾 متن رسید پرداختی #{payment_id}:\n\n{text_content}",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ تأیید", callback_data=f"approve_{payment_id}")],
                    [InlineKeyboardButton("❌ رد", callback_data=f"reject_{payment_id}")]
                ])
            )
        else:
            # Send the receipt image
            await context.bot.send_photo(
                chat_id=user_id,
                photo=file_id,
                caption=f"🧾 رسید پرداخت #{payment_id}",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton("✅ تأیید", callback_data=f"approve_{payment_id}")],
                    [InlineKeyboardButton("❌ رد", callback_data=f"reject_{payment_id}")]
                ])
            )

        # Inform admin that the receipt is sent
        await query.answer("رسید برای شما ارسال شد.")

    except Exception as e:
        logger.error(f"Error viewing receipt: {e}")
        await query.answer("خطا در نمایش رسید!")

async def refresh_config_status(query, context: ContextTypes.DEFAULT_TYPE):
    """Refresh the status of the current config"""
    # Extract email from the previous message
    message_text = query.message.text
    email_lines = [line for line in message_text.split('\n') if '📧 نام:' in line]

    if not email_lines:
        await query.edit_message_text("خطا در بازیابی اطلاعات کانفیگ.", reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    # Extract email from the line (format: "📧 نام: `email`")
    email_line = email_lines[0]
    email = email_line.split(':')[1]
    email = email.strip()
    # Get user_id and show status
    user_id = query.from_user.id
    await handle_show_status(query, email, user_id)

async def show_extend_options(query, context: ContextTypes.DEFAULT_TYPE):
    """Show options for extending a config"""
    # Extract email from the previous message
    message_text = query.message.text
    email_lines = [line for line in message_text.split('\n') if '📧 نام:' in line]

    if not email_lines:
        await query.edit_message_text("خطا در بازیابی اطلاعات کانفیگ.", reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    # Extract email from the line (format: "📧 نام: `email`")
    email_line = email_lines[0]
    email = email_line.split(':')[1]
    email = email.strip()
    server_id = get_server_for_config(email, query.from_user.id)
    server = get_server(server_id) if server_id else None
    if not server or not server['is_active']:
        await query.edit_message_text("سرور این سرویس در دسترس نیست.", reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    context.user_data['extending_email'] = email
    context.user_data['extending_message_id'] = query.message.message_id

    plans = build_vpn_plans(get_service_policy(), server_id=server_id)
    keyboard = get_vpn_extend_plans_keyboard(email, plans)

    await query.edit_message_text(
        "لطفاً میزان افزایش حجم را انتخاب کنید:\n\n"
        "بعد از انتخاب، روش پرداخت را مشخص کنید." if plans else "پلن تمدید فعالی برای این سرور وجود ندارد.",
        reply_markup=InlineKeyboardMarkup(keyboard)
    )

async def handle_extend_selection(query, data, user_id, context: ContextTypes.DEFAULT_TYPE):
    """Handle the selection of an extension amount."""
    policy = get_service_policy()
    if (
        'extending_email' not in context.user_data
        or context.user_data.get('extending_message_id') != query.message.message_id
    ):
        await query.edit_message_text("خطا در بازیابی اطلاعات کانفیگ.",
                                      reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    email = context.user_data['extending_email'].strip()
    server_id = get_server_for_config(email, user_id)
    server = get_server(server_id) if server_id else None
    if not server or not server['is_active']:
        await query.edit_message_text("سرور مربوطه یافت نشد.",
                                      reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    plans = build_vpn_plans(policy, server_id=server_id)
    if data.startswith("renew_"):
        selected_plan = next((p for p in plans.values() if data == f"renew_{p['plan_id']}"), None)
    else:
        selected_plan = plans.get(data.removeprefix("extend_plan_"))
    if not selected_plan:
        await query.edit_message_text("این پلن برای سرور سرویس شما فعال نیست.",
                                      reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    gb_amount = float(selected_plan['gb'])
    if policy['max_config_gb'] > 0:
        current_total_gb = None
        for config in get_user_configs(user_id):
            if config[1] == email:
                current_total_gb = float(config[3])
                break
        if current_total_gb is not None and current_total_gb + gb_amount > policy['max_config_gb']:
            reply_markup = InlineKeyboardMarkup(get_back_to_main_button())
            await query.edit_message_text(
                f"❗ این تمدید از محدودیت {policy['max_config_gb']}GB بیشتر می‌شود.",
                reply_markup=reply_markup,
            )
            return

    client_id = get_client_id_by_email(email, user_id)
    if not client_id:
        await query.edit_message_text("خطا در بازیابی اطلاعات کانفیگ.",
                                      reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    order = _build_order(
        'extension', f"تمدید {selected_plan['name']} ({gb_amount:g}GB)", gb_amount,
        selected_plan['price'], f"status_{email}",
        email=email, client_id=client_id, plan_key=selected_plan['plan_key'], server_id=server_id,
        expiry_rule=selected_plan['expiry_rule'],
    )
    await prompt_payment_method(query, context, order)
    logger.info(f"User {user_id} requested extension for {email} on {server_id} by {gb_amount}GB")

async def set_bot_commands(application):
    await application.bot.set_my_commands([
        ("start", "شروع کار با ربات"),
        ("referral", "لینک دعوت و پورسانت"),
        ("wallet", "مشاهده کیف پول"),
        ("support", "پشتیبانی"),
        ("admin", "پنل مدیریت (برای ادمین)")
    ])

async def set_chat_menu_button(application):
    menu_button = (
        MenuButtonWebApp(text="پنل سرویس‌ها", web_app=WebAppInfo(url=MINI_APP_URL))
        if MINI_APP_URL else MenuButtonCommands()
    )
    await application.bot.set_chat_menu_button(menu_button=menu_button)


async def configure_bot(application):
    await set_bot_commands(application)
    await set_chat_menu_button(application)
    if config.ATLASPAY_API_KEY:
        for pid in db.interrupted_atlas_payments():
            row = db.get_atlas_order(pid)
            await notify_atlas_review(application, row, row["received_toman"], "پردازش هنگام راه‌اندازی متوقف شده بود")
        application.job_queue.run_repeating(poll_atlas_payments, interval=25, first=2)

async def handle_server_selection(query, data, user_id, context):
    """Store the user's server choice and proceed to plans or gift."""
    server_id = data.removeprefix("select_server_")
    srv = get_server(server_id)
    if not srv or not srv['is_active']:
        await query.edit_message_text("سرور نامعتبر است.", reply_markup=InlineKeyboardMarkup(get_back_to_main_button()))
        return

    context.user_data['selected_server_id'] = server_id
    flow = context.user_data.get('server_flow', 'buy')
    if flow == 'gift':
        await handle_buy_service_gift(query, user_id, context)
    else:
        await handle_buy_service(query, user_id, context)

async def error_handler(update: object, context: ContextTypes.DEFAULT_TYPE):
    """Log uncaught bot errors with update context."""
    logger.exception("Unhandled bot error", exc_info=context.error)

def build_application():
    builder = ApplicationBuilder().token(BOT_TOKEN).post_init(configure_bot)
    if TELEGRAM_PROXY_URL:
        builder.proxy(TELEGRAM_PROXY_URL).get_updates_proxy(TELEGRAM_PROXY_URL)
    return builder.build()


def main():
    """Main function to start the bot"""
    init_db()
    application = build_application()

    # ---- Command handlers ----
    application.add_handler(CommandHandler("start", start_command))
    application.add_handler(CommandHandler("referral", referral_command))
    application.add_handler(CommandHandler("wallet", wallet_command))
    application.add_handler(CommandHandler("admin", admin_command))
    application.add_handler(CommandHandler("broadcast", broadcast_command))
    application.add_handler(CommandHandler("support", support_command))

    # ---- Assign flow: Callback handlers (specific ones first) ----
    application.add_handler(CallbackQueryHandler(
        lambda u, c: start_assign_client(
            u.callback_query,
            u.callback_query.data.replace("admin_assign_client_", ""),
            c,
        ),
        pattern=r"^admin_assign_client_",
    ))

    application.add_handler(CallbackQueryHandler(
        lambda u, c: pick_assign_user(
            u.callback_query,
            u.callback_query.data.replace("admin_assign_pick_", "").rsplit("_", 1)[0],
            int(u.callback_query.data.replace("admin_assign_pick_", "").rsplit("_", 1)[1]),
            c,
        ),
        pattern=r"^admin_assign_pick_",
    ))

    # ---- Main callback dispatcher (must come AFTER specific ones above) ----
    application.add_handler(CallbackQueryHandler(callback_handler))

    # ---- Media / text ----
    application.add_handler(MessageHandler(filters.PHOTO, handle_receipt))

    # Single text handler: dispatches internally to assign-flow or support flow
    async def _text_router(update, context):
        if context.user_data.get("assign_client_id"):
            return await handle_assign_client_message(update, context)
        return await handle_support_message(update, context)

    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, _text_router))

    application.add_error_handler(error_handler)

    logger.info("Starting notification service...")
    start_notification_service(application)

    logger.info("Bot started successfully!")
    application.run_polling()


if __name__ == "__main__":
    main()
