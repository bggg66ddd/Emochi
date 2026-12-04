"""Конфигурация проекта.

Настройки читаются в таком приоритете:
  1. переменные окружения (Render и любой другой хостинг);
  2. файл TOKEN.txt рядом с файлами проекта (обычный текстовый файл —
     открывается в Блокноте, формат: КЛЮЧ=значение, строки с # — комментарии);
  3. значение по умолчанию.

Пример TOKEN.txt лежит в репозитории — скопируй его и впиши свои данные.
"""
import os

_CONFIG_DIR = os.path.dirname(os.path.abspath(__file__))
TOKEN_TXT_PATH = os.path.join(_CONFIG_DIR, "TOKEN.txt")


def _load_token_txt(path: str = TOKEN_TXT_PATH) -> dict:
    """Парсит TOKEN.txt: строки KEY=VALUE; пустые строки и # — пропускаются."""
    values = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                values[key.strip().upper()] = value.strip()
    except OSError:
        pass
    return values


_TOKEN_TXT = _load_token_txt()


def _get(key: str, default=None) -> str:
    return os.getenv(key) or _TOKEN_TXT.get(key) or (default if default is not None else "")


def _get_int(key: str, default: int) -> int:
    try:
        return int(_get(key, str(default)))
    except (TypeError, ValueError):
        return default


def _get_float(key: str, default: float) -> float:
    try:
        return float(_get(key, str(default)))
    except (TypeError, ValueError):
        return default


def _get_bool(key: str, default: bool = False) -> bool:
    value = _get(key, "1" if default else "0").strip().lower()
    return value in ("1", "true", "yes", "on", "да")


# ------------------------- Telegram -------------------------
BOT_TOKEN: str = _get("BOT_TOKEN")

# Публичный адрес Mini App (https://…onrender.com или http://localhost:8080).
WEBAPP_URL: str = _get("WEBAPP_URL").strip()
# True, если адрес похож на настоящий (а не на плейсхолдер из шаблона):
WEBAPP_CONFIGURED: bool = bool(WEBAPP_URL) and "твой-сайт" not in WEBAPP_URL.lower()

# DEV_MODE=1 — веб-интерфейс открывается без Telegram (демо-пользователь).
# Только для локальной разработки! На публичном сервере обязательно 0.
DEV_MODE: bool = _get_bool("DEV_MODE", False)

# ------------------------- Веб-сервер -------------------------
PORT: int = _get_int("PORT", 8080)  # Render подставляет свой PORT из окружения

# ------------------------- OpenRouter (LLM) -------------------------
OPENROUTER_API_KEY: str = _get("OPENROUTER_API_KEY")
OPENROUTER_BASE_URL: str = "https://openrouter.ai/api/v1"

# Модель по умолчанию (бесплатная). Список: https://openrouter.ai/models?max=price%3A0
LLM_MODEL: str = _get("LLM_MODEL", "google/gemma-4-31b-it:free")

# Запасные бесплатные модели (пробуются автоматически при лимите/ошибке):
#   - nvidia/nemotron-3-ultra-550b-a55b:free
#   - baidu/ernie-5.5-flash-preview:free
#   - openrouter/free
FALLBACK_MODELS: list = [
    m.strip()
    for m in _get(
        "FALLBACK_MODELS",
        "nvidia/nemotron-3-ultra-550b-a55b:free,"
        "baidu/ernie-5.5-flash-preview:free,"
        "openrouter/free",
    ).split(",")
    if m.strip()
]

# --------------------- Параметры генерации ---------------------
MAX_TOKENS: int = _get_int("MAX_TOKENS", 2500)   # развёрнутые художественные ответы
TEMPERATURE: float = _get_float("TEMPERATURE", 0.85)

# --------------------- Долгосрочная память ---------------------
CONTEXT_LIMIT: int = _get_int("CONTEXT_LIMIT", 40)    # активное окно сообщений
COMPRESS_CHUNK: int = _get_int("COMPRESS_CHUNK", 15)  # сколько старых сжимать в летопись

# --------------- Изображения (Pollinations.ai, бесплатно, без ключа) ---------------
IMAGE_BASE_URL: str = (
    "https://image.pollinations.ai/prompt/{prompt}?width=1024&height=1024&nologo=true"
)

# --------------------- Прочее ---------------------
DB_PATH: str = _get("DB_PATH", os.path.join(_CONFIG_DIR, "database.db"))
TELEGRAM_MSG_LIMIT: int = 4000

# Заголовки для OpenRouter (вежливая атрибуция приложения)
OPENROUTER_SITE_URL: str = "https://github.com/telegram-roleplay-bot"
OPENROUTER_APP_NAME: str = "Telegram Roleplay Mini App"
