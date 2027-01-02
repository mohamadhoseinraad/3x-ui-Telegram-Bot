"""Atlas Pay hosted checkout. Provider data alone determines payment status."""
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from html import escape
from urllib.parse import urlsplit

import httpx
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

import config
import database as db

BASE = "https://api.atlaspay.space/api/v1"
MIN_AMOUNT = 50_000
MAX_AMOUNT = 2_000_000


def enabled():
    return bool(config.ATLASPAY_API_KEY) and db.atlas_settings().get("atlas_enabled", True)


def use_proxy():
    return db.atlas_settings().get("atlas_proxy", config.ATLASPAY_USE_PROXY)


def eligible(amount):
    return MIN_AMOUNT <= amount <= MAX_AMOUNT and int(amount) == amount and enabled()


async def request(method, path="/orders", **kwargs):
    if not config.ATLASPAY_API_KEY:
        raise ValueError("Atlas Pay disabled")
    proxy = None
    if use_proxy():
        if not config.TELEGRAM_PROXY_URL:
            raise ValueError("Atlas Pay proxy is unavailable")
        proxy = config.TELEGRAM_PROXY_URL
    async with httpx.AsyncClient(timeout=12, trust_env=False, proxy=proxy) as client:
        response = await client.request(method, BASE + path,
                                        headers={"X-API-Key": config.ATLASPAY_API_KEY}, **kwargs)
        response.raise_for_status()
        data = response.json()
        if not isinstance(data, dict) or data.get("success") is False:
            raise ValueError("Invalid Atlas Pay response")
        return data


def telegram_link(value):
    url = urlsplit(value)
    if url.scheme != "https" or url.netloc != "t.me" or not url.path.strip("/"):
        raise ValueError("Invalid payment link")
    return value


def destination_lines(data):
    """Only show a complete destination explicitly identified by this order."""
    number = re.sub(r"[ -]", "", str(data.get("cardNumber", "")))
    if not re.fullmatch(r"[0-9]{16}", number):
        return []
    lines = [f"💳 شماره کارت مقصد: <code>{number}</code>"]
    for label, value in (("👤 به نام", data.get("cardHolderName")), ("🏦 بانک", data.get("bankName"))):
        if isinstance(value, str) and value.strip():
            lines.append(f"{label}: <b>{escape(value.strip())}</b>")
    return lines


def checkout_message(order, data, deadline, payment_link, receipt_link):
    base = int(order["amount"])
    total = data["totalAmountToman"]
    iran_time = deadline.astimezone(timezone(timedelta(hours=3, minutes=30)))
    lines = [
        "💳 <b>پرداخت کارت‌به‌کارت (اطلس‌پی)</b>",
        escape(order["label"]), "",
        f"💰 مبلغ پایه: <b>{base:,} تومان</b>",
        f"➕ کارمزد و مبلغ شناسایی واریز: <b>{total - base:,} تومان</b>",
        f"💵 مبلغ قابل پرداخت: <b>{total:,} تومان</b>",
    ]
    if order["kind"] == "wallet_topup":
        lines.append(f"💼 مبلغ شارژ کیف پول پس از تأیید: <b>{base:,} تومان</b>")
    lines.extend([
        "", "⚠️ مبلغ قابل پرداخت را دقیقاً و بدون گرد کردن واریز کنید. اختلاف مبلغ ممکن است باعث تأخیر یا لغو سفارش شود.", "",
    ])
    lines.extend(destination_lines(data) or [
        "💳 برای دیدن شماره کارت مقصد، دکمه «پرداخت» را بزنید. فقط به کارت همین سفارش واریز کنید.",
    ])
    lines.extend([
        "", f"⏱ مهلت پرداخت: ۲۰ دقیقه از زمان ثبت سفارش، تا ساعت <b>{iran_time:%H:%M:%S}</b> به وقت ایران ({iran_time:%Y-%m-%d})",
        f"🔖 کد پیگیری: <code>{escape(str(data['trackingCode']))}</code>",
        "", "🌐 لینک پرداخت اطلس‌پی:", escape(payment_link), "",
        "✅ پس از واریز منتظر تأیید خودکار بمانید. اگر بعد از ۲ دقیقه تأیید نشد، رسید را فقط یک بار در اطلس‌پی ارسال کنید.",
    ])
    if receipt_link:
        lines.extend(["📎 ارسال تصویر رسید در ربات اطلس‌پی (بدون نیاز به مینی‌اپ):", escape(receipt_link)])
    return "\n".join(lines)


async def checkout(user_id, order):
    amount = order["amount"]
    if not eligible(amount):
        raise ValueError("Invalid Atlas Pay amount")
    ref = uuid.uuid4().hex
    data = await request("POST", json={
        "baseAmountToman": int(amount), "customerTelegramId": user_id, "merchantOrderRef": ref,
    })
    oid, total = data["orderId"], data["totalAmountToman"]
    deadline = datetime.fromisoformat(data["paymentDeadlineAt"])
    if (type(oid) is not int or oid <= 0 or type(total) is not int or total < amount
            or deadline.tzinfo is None or deadline.timestamp() <= time.time()):
        raise ValueError("Invalid checkout details")
    payment_link = telegram_link(data["customerStartLink"])
    buttons = [[InlineKeyboardButton("💳 پرداخت", url=payment_link)]]
    receipt_link = telegram_link(data["receiptBotLink"]) if data.get("receiptBotLink") else None
    if receipt_link:
        buttons.append([InlineKeyboardButton("📎 ارسال رسید", url=receipt_link)])
    text = checkout_message(order, data, deadline, payment_link, receipt_link)
    pid = db.save_atlas_order(user_id, order, ref, oid, total, int(deadline.timestamp()))
    buttons.append([InlineKeyboardButton("🔄 بررسی پرداخت", callback_data=f"atlas_check_{pid}")])
    return text, InlineKeyboardMarkup(buttons)


def validate(data, row):
    if (data.get("success") is not True or data.get("id") != row["order_id"]
            or data.get("merchantOrderRef") != row["merchant_ref"]
            or data.get("totalAmountToman") != row["total_toman"]
            or not isinstance(data.get("status"), str)):
        raise ValueError("Atlas Pay order mismatch")


async def verify(row, interactive):
    """Return a local state and received amount. Expired payments remain checkable."""
    path = f"/orders/{row['order_id']}"
    observations = []
    if not interactive:
        data = await request("GET", path)
        validate(data, row)
        if data["status"] not in ("settled", "confirmed"):
            status = data["status"]
            return (status if status in ("expired", "rejected", "cancelled", "disputed") else "waiting"), None
        observations.append(data)

    data = await request("POST", path + "/verify")
    validate(data, row)
    status = data["status"]
    if status in ("rejected", "cancelled", "disputed", "expired"):
        return status, None
    if data.get("paid") is not True or status not in ("confirmed", "settled"):
        return "waiting", None
    received = None
    for observation in [data, *observations]:
        amount = observation.get("actualReceivedAmountToman")
        if amount is not None:
            if type(amount) is not int or amount < 0:
                raise ValueError("Invalid received amount")
            received = amount
        if observation.get("requiresManualDelivery") is not False or (
                amount is not None and amount < row["total_toman"]):
            return "atlas_review", received
    if row["payment_type"] == "wallet_topup":
        return "approved", received
    server = db.get_server(row["server_id"])
    if not server or not server["is_active"]:
        return "atlas_review", received
    if server.get("type") == "manual":
        return "pending", received
    return "atlas_processing", received
