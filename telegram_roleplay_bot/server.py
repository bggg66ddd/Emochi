"""Бэкенд Mini App: aiohttp-сервер, работающий в одном процессе с ботом.

Раздаёт статику webapp/ (вместе с папкой webapp/covers — реальные обложки)
и обрабатывает API:
  GET  /api/characters?filter=all|mine|<фандом> — каталог героев (с обложками)
  GET  /api/covers                             — пул обложек для выбора
  GET  /api/history?character_id=N              — последние сообщения диалога
  POST /api/chat        {character_id, message | regenerate: true}
  POST /api/image       {character_id}  → URL картины сцены (Pollinations)
  POST /api/voice       {character_id}  → audio/mpeg (edge-tts + запасной Google)
  POST /api/reset       {character_id}
  POST /api/new_character {name, fandom, prompt, appearance, greeting, voice, cover}
  POST /api/cover       {character_id, cover} — сменить обложку своего героя
  GET/POST /api/persona — персона {{user}}
  GET/POST /api/model   — текущая модель OpenRouter и список доступных
  GET  /api/health      — проверка живости (для Render, без авторизации)

Авторизация: заголовок X-Telegram-Init-Data (официальная HMAC-подпись
Telegram Mini Apps) — user_id нельзя подделать. При DEV_MODE=1 (только
локальная разработка) запросы без initData выполняются под демо-пользователем.
"""
import asyncio
import json
import logging
import os
import re

from aiohttp import web

import config
import database as db
import seed_data
import services
from webauth import validate_init_data

logger = logging.getLogger(__name__)

WEBAPP_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "webapp")
COVERS_DIR = os.path.join(WEBAPP_DIR, "covers")

# Допустимое имя файла обложки (безопасность: никакого пути вглубь).
COVER_FILE_RE = re.compile(r"^[\wа-яёА-ЯЁ-]+\.(jpg|jpeg|png)$", re.IGNORECASE)

# Голоса из выпадающего списка конструктора героев
VOICE_CHOICES = [
    {"value": "male", "label": "Мужской"},
    {"value": "female", "label": "Женский"},
    {"value": "deep", "label": "Глубокий"},
    {"value": "bright", "label": "Звонкий"},
]


# ============================================================
#  Аутентификация Telegram Mini App
# ============================================================

async def _check_auth(request: web.Request, handler):
    """Проверка initData: DEV_MODE → демо-пользователь, иначе валидация подписи."""
    if not request.path.startswith("/api/") or request.path == "/api/health":
        return await handler(request)

    if config.DEV_MODE:
        request["user"] = {"user_id": 1, "name": "Demo", "username": "demo"}
        return await handler(request)

    init_data = request.headers.get("X-Telegram-Init-Data", "")
    user = validate_init_data(init_data, config.BOT_TOKEN)
    if not user:
        return web.json_response({"error": "Открой приложение через Telegram"},
                                 status=401)
    request["user"] = user
    return await handler(request)


async def auth_middleware(app: web.Application, handler):
    """Middleware авторизации (стиль aiohttp 3.13+): вызывается как
    `await auth_middleware(app, handler)` и возвращает обёртку-хендлер."""
    async def wrapped(request: web.Request):
        return await _check_auth(request, handler)
    return wrapped


def json_error(status: int, message: str) -> web.Response:
    return web.json_response({"error": message}, status=status)


async def read_json(request: web.Request) -> dict:
    try:
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return {}


# ============================================================
#  Хелперы домена
# ============================================================

def list_cover_files() -> list:
    """Все обложки из webapp/covers (для пикера в конструкторе героев)."""
    if not os.path.isdir(COVERS_DIR):
        return []
    files = [
        f for f in sorted(os.listdir(COVERS_DIR))
        if COVER_FILE_RE.match(f)
    ]
    return [{"file": f, "url": f"/static/covers/{f}"} for f in files]


def cover_avatar_url(cover: str) -> str:
    """URL обложки персонажа, если файл валиден и лежит в covers/,
    иначе пустая строка (вызывающий код вернётся к Pollinations)."""
    cover = (cover or "").strip().replace("\\", "/").split("/")[-1]
    if cover and COVER_FILE_RE.match(cover) and os.path.exists(
        os.path.join(COVERS_DIR, cover)
    ):
        return f"/static/covers/{cover}"
    return ""


def character_to_json(character) -> dict:
    """Карточка героя для каталога Mini App. Обложка берётся из локального
    файла webapp/covers (реальный арт); если её нет — генерируется по
    внешности через Pollinations."""
    avatar_url = cover_avatar_url(character["cover"]) if "cover" in character.keys() else ""
    if not avatar_url:
        avatar_url = services.build_scene_image_url(
            character["appearance_prompt"], seed=character["id"]
        )
    return {
        "id": character["id"],
        "name": character["name"],
        "fandom": character["fandom"],
        "greeting": character["greeting"],
        "voice": character["voice"],
        "cover": character["cover"] if "cover" in character.keys() else "",
        "is_custom": bool(character["is_custom"]),
        "avatar_url": avatar_url,
    }


def available_models() -> list:
    return [config.LLM_MODEL] + [m for m in config.FALLBACK_MODELS
                                 if m != config.LLM_MODEL]


async def load_character(request: web.Request):
    """Валидный активный персонаж запроса или None (с проверкой владельца
    для собственных героев)."""
    data = await read_json(request) if request.method == "POST" else dict(request.query)
    try:
        character_id = int(data.get("character_id", 0))
    except (TypeError, ValueError):
        return None, data
    character = await db.get_character(character_id) if character_id else None
    if not character:
        return None, data
    user_id = request["user"]["user_id"]
    if character["is_custom"] and character["created_by"] not in (user_id, None):
        return None, data  # чужой собственный герой недоступен
    return character, data


def schedule_memory_update(user_id: int, character_id: int, character_name: str) -> None:
    """Фоновое сжатие старых сообщений в летопись (не блокирует ответ)."""

    async def _job() -> None:
        try:
            await services.maybe_compress_memory(user_id, character_id, character_name)
        except Exception:  # noqa: BLE001
            logger.exception("Ошибка фонового обновления летописи")

    asyncio.create_task(_job())


# ============================================================
#  API-эндпоинты
# ============================================================

async def api_characters(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    flt = request.query.get("filter", "all")
    if flt == "mine":
        rows = await db.list_characters(mine_for=user_id)
    elif flt and flt != "all":
        rows = await db.list_characters(fandom=flt)
    else:
        rows = await db.list_characters()
    return web.json_response({
        "characters": [character_to_json(c) for c in rows],
        "fandoms": await db.get_fandoms(),
        "voice_choices": VOICE_CHOICES,
    })


async def api_history(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    try:
        character_id = int(request.query.get("character_id", 0))
    except ValueError:
        return json_error(400, "Некорректный character_id")
    character = await db.get_character(character_id) if character_id else None
    if not character:
        return json_error(404, "Персонаж не найден")
    if character["is_custom"] and character["created_by"] not in (user_id, None):
        return json_error(403, "Это не твой герой")
    rows = await db.get_recent_messages(user_id, character_id, 100)
    return web.json_response({
        "messages": [{"id": m["id"], "role": m["role"], "content": m["content"]}
                     for m in rows],
        "summary": await db.get_summary(user_id, character_id),
        "model": (await db.get_settings(user_id))["model"] or config.LLM_MODEL,
    })


async def api_chat(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    character, data = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")

    persona = await db.get_persona(user_id)
    settings = await db.get_settings(user_id)
    model = settings["model"] or config.LLM_MODEL

    # Режим «перегенерировать»: убираем последний ответ персонажа.
    if data.get("regenerate"):
        await db.delete_last_assistant_message(user_id, character["id"])
    else:
        message = (data.get("message") or "").strip()
        if not message:
            return json_error(400, "Пустое сообщение")
        if len(message) > 4000:
            message = message[:4000]
        await db.add_message(user_id, character["id"], "user", message)

    try:
        reply = await services.roleplay_reply(user_id, character, persona, model)
    except Exception as exc:  # noqa: BLE001
        logger.error("LLM ошибка (webapp): %s", exc)
        return json_error(502, "Все модели сейчас недоступны "
                               "(лимит OpenRouter). Попробуй позже или смени модель.")

    schedule_memory_update(user_id, character["id"], character["name"])
    return web.json_response({"reply": reply, "model": model})


async def api_image(request: web.Request) -> web.Response:
    character, _ = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    return web.json_response({
        "url": services.build_scene_image_url(character["appearance_prompt"]),
        "caption": f"📸 Сцена с «{character['name']}»",
    })


async def api_voice(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    character, _ = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    last = await db.get_last_message(user_id, character["id"], role="assistant")
    if not last:
        return json_error(404, "Пока нечего озвучивать")
    try:
        path = await services.synthesize_voice(last["content"], character["voice"])
    except ValueError as exc:
        return json_error(422, str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ошибка озвучки: %s", exc)
        return json_error(
            502,
            f"Озвучка недоступна: {type(exc).__name__}. "
            "Запасной синтез тоже не ответил — проверь интернет и попробуй ещё раз.",
        )
    try:
        with open(path, "rb") as f:
            audio = f.read()
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return web.Response(body=audio, content_type="audio/mpeg")


async def api_reset(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    character, _ = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    await db.reset_dialog(user_id, character["id"])
    return web.json_response({"ok": True})


async def api_covers(request: web.Request) -> web.Response:
    """Пул обложек (webapp/covers) для пикера в конструкторе героев."""
    return web.json_response({"covers": list_cover_files()})


async def api_new_character(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    data = await read_json(request)
    name = (data.get("name") or "").strip()[:64]
    fandom = (data.get("fandom") or "Свой мир").strip()[:64]
    prompt = (data.get("prompt") or "").strip()[:4000]
    appearance = (data.get("appearance") or "").strip()[:900]
    greeting = (data.get("greeting") or "").strip()[:2000]
    voice = data.get("voice") if data.get("voice") in services.VOICE_PRESETS else "male"
    # Обложка: только файл из разрешённого пула (защита от подстановки пути).
    cover = cover_avatar_url(data.get("cover") or "")
    cover = os.path.basename(cover) if cover else ""

    if len(name) < 2:
        return json_error(400, "Имя должно быть не короче 2 символов")
    if len(prompt) < 20:
        return json_error(400, "Опиши характер подробнее (минимум 20 символов)")

    if not greeting:
        greeting = (
            f"*{name} появляется перед тобой — сцена начинается.*\n\n"
            f"«Итак, {name} смотрит прямо на тебя, {{{{user}}}}. С чего начнём?»"
        )

    character_id = await db.add_character(
        name=name,
        fandom=fandom,
        system_prompt=services.build_custom_system_prompt(name, fandom, prompt),
        appearance_prompt=(
            f"{name} from {fandom}. {appearance or prompt}"
        )[:900],
        greeting=greeting,
        voice=voice,
        cover=cover,
        is_custom=True,
        created_by=user_id,
    )
    await db.set_current_character(user_id, character_id)
    character = await db.get_character(character_id)
    return web.json_response({"character": character_to_json(character)})


async def api_cover(request: web.Request) -> web.Response:
    """Смена обложки СВОЕГО героя (карточку чужого менять нельзя)."""
    user_id = request["user"]["user_id"]
    character, data = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    if not character["is_custom"] or character["created_by"] != user_id:
        return json_error(403, "Менять обложку можно только у своих героев")
    cover = cover_avatar_url(data.get("cover") or "")
    cover = os.path.basename(cover) if cover else ""
    await db.set_cover(character["id"], cover)
    character = await db.get_character(character["id"])
    # Обновим карточку в состоянии каталога на фронте
    return web.json_response({"character": character_to_json(character)})


async def api_persona_get(request: web.Request) -> web.Response:
    persona = await db.get_persona(request["user"]["user_id"])
    if not persona:
        return web.json_response({"name": "", "appearance": "", "personality": ""})
    return web.json_response({
        "name": persona["name"],
        "appearance": persona["appearance"],
        "personality": persona["personality"],
    })


async def api_persona_post(request: web.Request) -> web.Response:
    data = await read_json(request)
    name = (data.get("name") or "").strip()[:64]
    appearance = (data.get("appearance") or "").strip()[:500]
    personality = (data.get("personality") or "").strip()[:500]
    await db.save_persona(request["user"]["user_id"], name, appearance, personality)
    return web.json_response({"ok": True, "name": name or "Путник"})


async def api_model_get(request: web.Request) -> web.Response:
    settings = await db.get_settings(request["user"]["user_id"])
    return web.json_response({
        "current": settings["model"] or config.LLM_MODEL,
        "available": available_models(),
    })


async def api_model_post(request: web.Request) -> web.Response:
    data = await read_json(request)
    model = (data.get("model") or "").strip()
    if model not in available_models():
        return json_error(400, "Модель недоступна")
    await db.set_model(request["user"]["user_id"], model)
    return web.json_response({"ok": True, "model": model})


async def api_health(request: web.Request) -> web.Response:
    return web.json_response({"ok": True, "app": "telegram-roleplay-mini-app"})


# ============================================================
#  Сборка приложения
# ============================================================

async def index_handler(request: web.Request) -> web.Response:
    return web.FileResponse(os.path.join(WEBAPP_DIR, "index.html"))


def create_app() -> web.Application:
    app = web.Application(client_max_size=2 * 1024 * 1024)
    app.middlewares.append(auth_middleware)

    app.router.add_get("/", index_handler)
    app.router.add_static("/static/", WEBAPP_DIR)

    app.router.add_get("/api/characters", api_characters)
    app.router.add_get("/api/covers", api_covers)
    app.router.add_get("/api/history", api_history)
    app.router.add_post("/api/chat", api_chat)
    app.router.add_post("/api/image", api_image)
    app.router.add_post("/api/voice", api_voice)
    app.router.add_post("/api/reset", api_reset)
    app.router.add_post("/api/new_character", api_new_character)
    app.router.add_post("/api/cover", api_cover)
    app.router.add_get("/api/persona", api_persona_get)
    app.router.add_post("/api/persona", api_persona_post)
    app.router.add_get("/api/model", api_model_get)
    app.router.add_post("/api/model", api_model_post)
    app.router.add_get("/api/health", api_health)

    return app
