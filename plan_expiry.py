"""Expiration rules shared by the Telegram plan catalog and fulfillment."""

import re
import time
from datetime import datetime


DAY_MS = 86_400_000


def parse_plan_expiry(value):
    """Normalize a day count or an ISO calendar date."""
    value = value.strip().lower()
    if re.fullmatch(r"[0-9]{1,5}d?", value):
        days = int(value.rstrip("d"))
        if days > 0:
            return f"{days}d"
    if re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    raise ValueError("Expected a positive day count or YYYY-MM-DD")


def plan_expiry_ms(rule, policy, *, current_expiry_ms=0, now_ms=None):
    """Resolve a saved expiration rule at fulfillment time."""
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    if not rule:
        expiry_ms = policy["global_expiry_time_ms"]
    elif rule.endswith("d"):
        expiry_ms = max(now_ms, current_expiry_ms) + int(rule[:-1]) * DAY_MS
    else:
        expiry = datetime.strptime(rule, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
        expiry_ms = int(expiry.timestamp() * 1000)
    if expiry_ms <= now_ms:
        raise ValueError("تاریخ انقضای این پلن گذشته است.")
    return expiry_ms


def plan_expiry_label(rule):
    if not rule:
        return "تا تاریخ سراسری"
    if rule.endswith("d"):
        return f"{int(rule[:-1])} روز"
    return f"تا {rule}"
