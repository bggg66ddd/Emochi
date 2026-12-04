"""Валидация Telegram WebApp initData.

Все /api/* запросы Mini App обязаны нести заголовок
X-Telegram-Init-Data с оригинальным initData от Telegram. Подпись
проверяется HMAC-SHA256 по официальному алгоритму (ключ —
HMAC("WebAppData", BOT_TOKEN)), поэтому user_id нельзя подделать.

Документация: https://core.telegram.org/bots/webapps#validating-data-received-via-the-mini-app
"""
import hashlib
import hmac
import json
import time
from urllib.parse import parse_qsl

# initData старше 7 дней считается просроченной
MAX_AGE_SECONDS = 7 * 24 * 60 * 60


def validate_init_data(init_data: str, bot_token: str,
                       max_age: int = MAX_AGE_SECONDS):
    """Проверяет подпись initData. Возвращает
    {"user_id": int, "name": str, "username": str} или None."""
    if not init_data or not bot_token:
        return None
    try:
        pairs = dict(parse_qsl(init_data, keep_blank_values=True))
    except Exception:
        return None

    received_hash = pairs.pop("hash", None)
    if not received_hash:
        return None

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(pairs.items()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode(), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode(),
                             hashlib.sha256).hexdigest()
    if not hmac.compare_digest(computed_hash, received_hash):
        return None

    try:
        auth_date = int(pairs.get("auth_date", "0"))
    except ValueError:
        return None
    if auth_date <= 0 or time.time() - auth_date > max_age:
        return None

    try:
        user = json.loads(pairs.get("user", "{}"))
        user_id = int(user.get("id", 0))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None
    if not user_id:
        return None

    return {
        "user_id": user_id,
        "name": (user.get("first_name") or "").strip() or f"id{user_id}",
        "username": (user.get("username") or "").strip(),
    }
