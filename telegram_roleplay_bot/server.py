"""Бэкенд Mini App: aiohttp-сервер, работающий в одном процессе с ботом.

Раздаёт статику webapp/ (вместе с папкой webapp/covers — реальные обложки)
и обрабатывает API:
  GET  /api/characters?filter=all|mine|<фандом> — каталог героев (с обложками)
  GET  /api/covers                             — пул обложек для выбора
  POST /api/upload_cover  multipart «file»     — загрузка СВОЕЙ картинки обложки
  GET  /api/album                              — «Альбом» (фото сцен из чатов)
  DELETE /api/album?id=N                       — убрать фото из альбома
  GET  /api/history?character_id=N              — последние сообщения диалога
  POST /api/chat        {character_id, message | regenerate: true | continue: true}
                         → {reply, suggestions, reply_id, user_message_id}
  GET  /api/affinity?character_id=N            — ❤️ близость (очки/уровень/прогресс)
  GET/POST /api/voice_pref                     — 🎙 голос для любого героя
  GET  /api/recent                             — 📜 «Продолжить истории»
  GET  /api/search?character_id&q=             — 🔍 поиск по диалогу
  GET  /api/export?character_id=N              — 📤 выгрузка диалога в TXT
  POST /api/twist       {character_id}         — 🎲 сюжетный поворот («режиссёр»)
  POST /api/image       {character_id}  → URL картины сцены (Pollinations)
  POST /api/voice       {character_id}  → audio/mpeg (edge-tts + запасной Google)
  GET  /api/voice_book?character_id=N   → 📖 аудио-книга: весь диалог одним mp3
                                           (герой — своим голосом, автор — «male»)
  POST /api/react       {message_id, emoji}  — 😍 реакция на сообщение (toggle)
  GET/POST /api/lore    📌 заметки о сюжете (всегда в промпте LLM)
  POST /api/checkin     🎁 ежедневная отметка (стрик)
  GET  /api/profile     📊 статистика профиля
  GET  /api/album                              — «Альбом» (фото сцен из чатов)
  DELETE /api/album?id=N                       — убрать фото из альбома
  GET/POST /api/favorite / DELETE?id=N         — «Сохранённое» (⭐ сообщения)
  DELETE /api/message?id=N                     — удалить одно сообщение
  GET/POST /api/prefs                          — авто-озвучка и другие настройки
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
import time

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
COVER_FILE_RE = re.compile(r"^[\wа-яёА-ЯЁ-]+\.(jpg|jpeg|png|webp)$", re.IGNORECASE)

# Типы картинок, которые можно загрузить как свою обложку (без Pillow:
# сохраняем как есть, максимум 8 МБ).
UPLOAD_TYPES = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}
UPLOAD_MAX_BYTES = 8 * 1024 * 1024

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
        # Данные для «📤 Поделиться героем» (импорт карточки на другом устройстве)
        "appearance_prompt": (
            character["appearance_prompt"]
            if "appearance_prompt" in character.keys() else ""
        ),
        "raw_prompt": (
            character["raw_prompt"] if "raw_prompt" in character.keys() else ""
        ),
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
    reactions = await db.get_reactions_map(user_id, character_id)
    return web.json_response({
        "messages": [{"id": m["id"], "role": m["role"], "content": m["content"],
                      "reactions": reactions.get(m["id"], {})}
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
    user_message_id = None
    extra_user = None
    if data.get("regenerate"):
        await db.delete_last_assistant_message(user_id, character["id"])
    elif data.get("continue"):
        # ⏩ «Продолжить сцену»: герой играет дальше без хода пользователя.
        extra_user = ("(Продолжи сцену самостоятельно: двигай сюжет дальше, "
                      "не задавая собеседнику прямых вопросов о действиях.)")
    else:
        message = (data.get("message") or "").strip()
        if not message:
            return json_error(400, "Пустое сообщение")
        if len(message) > 4000:
            message = message[:4000]
        user_message_id = await db.add_message(user_id, character["id"], "user", message)
        await db.add_affinity(user_id, character["id"], 2)   # ❤️ близость за ход

    try:
        reply, reply_id, suggestions = await services.roleplay_reply(
            user_id, character, persona, model, extra_user=extra_user
        )
    except Exception as exc:  # noqa: BLE001
        logger.error("LLM ошибка (webapp): %s", exc)
        return json_error(502, "Все модели сейчас недоступны "
                               "(лимит OpenRouter). Попробуй позже или смени модель.")

    schedule_memory_update(user_id, character["id"], character["name"])
    return web.json_response({
        "reply": reply,
        "reply_id": reply_id,
        "user_message_id": user_message_id,
        "suggestions": suggestions,
        "model": model,
    })


async def api_affinity(request: web.Request) -> web.Response:
    """❤️ Близость с героем: очки, уровень, прогресс, статистика чата."""
    user_id = request["user"]["user_id"]
    try:
        character_id = int(request.query.get("character_id", 0))
    except ValueError:
        return json_error(400, "Некорректный character_id")
    character = await db.get_character(character_id) if character_id else None
    if not character:
        return json_error(404, "Персонаж не найден")
    info = await db.get_affinity(user_id, character_id)
    return web.json_response(info)


async def api_voice_pref(request: web.Request) -> web.Response:
    """🎙 Свой голос для ЛЮБОГО героя (даже встроенного).
    GET  — голос из query (?character_id=N);
    POST — {character_id, voice} в теле (как шлёт клиент)."""
    user_id = request["user"]["user_id"]
    if request.method == "POST":
        data = await read_json(request)
        try:
            character_id = int(data.get("character_id") or 0)
        except (TypeError, ValueError):
            return json_error(400, "Некорректный character_id")
        voice = data.get("voice")
        if voice not in [v["value"] for v in VOICE_CHOICES]:
            return json_error(400, "Неизвестный голос")
        if not character_id:
            return json_error(400, "Некорректный character_id")
        await db.set_voice_pref(user_id, character_id, voice)
        return web.json_response({"ok": True, "voice": voice})
    try:
        character_id = int(request.query.get("character_id", 0))
    except ValueError:
        return json_error(400, "Некорректный character_id")
    return web.json_response({
        "voice": await db.get_voice_pref(user_id, character_id),
        "choices": VOICE_CHOICES,
    })


async def api_recent(request: web.Request) -> web.Response:
    """📜 «Продолжить истории»: последние чаты пользователя."""
    user_id = request["user"]["user_id"]
    rows = await db.list_recent_dialogs(user_id, limit=6)
    items = []
    for r in rows:
        snippet = " ".join(str(r["content"]).split())[:90]
        items.append({
            "character_id": r["character_id"],
            "character_name": r["character_name"] or "Герой",
            "avatar_url": cover_avatar_url(r["cover"]) if r["cover"] else "",
            "role": r["role"],
            "snippet": snippet,
            "created_at": r["created_at"],
        })
    return web.json_response({"items": items})


async def api_search(request: web.Request) -> web.Response:
    """🔍 Поиск по сообщениям текущего диалога."""
    user_id = request["user"]["user_id"]
    try:
        character_id = int(request.query.get("character_id", 0))
    except ValueError:
        return json_error(400, "Некорректный character_id")
    q = (request.query.get("q") or "").strip()
    if len(q) < 2:
        return json_error(400, "Введи минимум 2 символа")
    rows = await db.search_messages(user_id, character_id, q)
    return web.json_response({
        "items": [{"id": r["id"], "role": r["role"], "content": r["content"],
                   "created_at": r["created_at"]} for r in rows],
    })


async def api_export(request: web.Request) -> web.Response:
    """📤 Экспорт диалога в текстовый файл (скачивается из чата)."""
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
    rows = await db.get_recent_messages(user_id, character_id, 200)
    summary = await db.get_summary(user_id, character_id)
    lines = [
        "🎭 РОЛЕВОЙ ДИАЛОГ — " + character["name"] + " (" + character["fandom"] + ")",
        "Экспорт из Telegram Roleplay Mini App · " + time.strftime("%Y-%m-%d %H:%M"),
        "=" * 50,
    ]
    if summary:
        lines += ["📜 ЛЕТОПИСЬ:", summary, "-" * 50]
    who = {"user": "Ты", "assistant": character["name"], "scene": "🎬 Сюжет"}
    for m in rows:
        stamp = (m["created_at"] or "")[:16]
        lines.append(f"\n[{stamp}] {who.get(m['role'], m['role'])}:")
        lines.append(m["content"])
    body = "\n".join(lines)
    return web.Response(
        text=body,
        content_type="text/plain",
        charset="utf-8",
        headers={
            "Content-Disposition":
                f'attachment; filename="roleplay_{character_id}.txt"'
        },
    )


async def api_twist(request: web.Request) -> web.Response:
    """🎲 Сюжетный твист: «режиссёр» вносит поворот в текущую сцену."""
    user_id = request["user"]["user_id"]
    character, _ = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    persona = await db.get_persona(user_id)
    settings = await db.get_settings(user_id)
    model = settings["model"] or config.LLM_MODEL
    try:
        twist_id = await services.generate_twist(user_id, character, persona, model)
    except Exception as exc:  # noqa: BLE001
        logger.error("Твист не удался: %s", exc)
        return json_error(502, "Модели недоступны — попробуй позже")
    twist_row = await db.get_message_by_id(twist_id)
    return web.json_response({
        "id": twist_id,
        "text": twist_row["content"] if twist_row else "",
    })


async def api_image(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    character, _ = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    url = services.build_scene_image_url(character["appearance_prompt"])
    # Каждое сгенерированное фото попадает в «Альбом» (как в Emochi).
    try:
        await db.add_album_image(user_id, character["id"], url)
    except Exception:  # noqa: BLE001
        logger.exception("Не удалось добавить фото в альбом")
    return web.json_response({
        "url": url,
        "caption": f"📸 Сцена с «{character['name']}»",
    })


async def api_album_get(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    rows = await db.list_album(user_id)
    images = []
    for r in rows:
        images.append({
            "id": r["id"],
            "character_id": r["character_id"],
            "character_name": r["character_name"] or "Герой",
            "character_avatar": (
                cover_avatar_url(r["cover"])
                if r["cover"] and "cover" in r.keys() else ""
            ),
            "url": r["url"],
            "created_at": r["created_at"],
        })
    return web.json_response({"images": images})


async def api_album_delete(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    try:
        image_id = int(request.query.get("id", 0))
    except ValueError:
        return json_error(400, "Некорректный id")
    removed = await db.delete_album_image(user_id, image_id)
    if not removed:
        return json_error(404, "Фото не найдено")
    return web.json_response({"ok": True})


async def api_upload_cover(request: web.Request) -> web.Response:
    """Загрузка собственной картинки обложки (multipart/form-data, поле file).

    Картинка сохраняется в webapp/covers/upload_<user>_<ts>.<ext> и дальше
    работает как любая обложка из пула: её можно выбрать для своего героя.
    """
    user_id = request["user"]["user_id"]
    try:
        post = await request.post()
    except Exception:  # noqa: BLE001
        return json_error(400, "Не удалось прочитать файл (нужен multipart)")
    field = post.get("file")
    if field is None or isinstance(field, str):
        return json_error(400, "Файл не передан (поле «file»)")
    data = field.file.read()
    if not data:
        return json_error(400, "Файл пустой")
    if len(data) > UPLOAD_MAX_BYTES:
        return json_error(400, "Слишком большая картинка (максимум 8 МБ)")

    ctype = (field.content_type or "").split(";")[0].strip().lower()
    ext = UPLOAD_TYPES.get(ctype)
    if not ext and field.filename and "." in field.filename:
        guess = field.filename.rsplit(".", 1)[1].lower()
        if guess in ("jpg", "jpeg", "png", "webp"):
            ext = ".jpg" if guess in ("jpg", "jpeg") else f".{guess}"
    if not ext:
        return json_error(400, "Поддерживаются только JPG, PNG или WEBP")
    # Простая проверка «магических байтов» — не картинка, не сохраняем.
    if not (data[:3] == b"\xff\xd8\xff"           # JPEG
            or data[:8] == b"\x89PNG\r\n\x1a\n"    # PNG
            or data[:4] == b"RIFF"):               # WEBP (RIFF....WEBP)
        return json_error(400, "Файл не похож на изображение")

    os.makedirs(COVERS_DIR, exist_ok=True)
    name = f"upload_{user_id}_{int(time.time())}{ext}"
    with open(os.path.join(COVERS_DIR, name), "wb") as f:
        f.write(data)
    logger.info("Пользователь %d загрузил обложку %s (%d КБ)",
                user_id, name, len(data) // 1024)
    return web.json_response({
        "file": name,
        "url": f"/static/covers/{name}",
    })


async def api_voice(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    character, _ = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    last = await db.get_last_message(user_id, character["id"], role="assistant")
    if not last:
        return json_error(404, "Пока нечего озвучивать")
    # Голос, выбранный пользователем в настройках, важнее голоса героя.
    voice = await db.get_voice_pref(user_id, character["id"]) or character["voice"]
    try:
        path = await services.synthesize_voice(
            last["content"], voice, character["name"]
        )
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


async def api_voice_book(request: web.Request) -> web.Response:
    """📖 Аудио-книга: весь диалог одним mp3. Реплики героя — его голосом,
    реплики пользователя — голосом автора («male»), сцены — рассказчиком."""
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
    voice = await db.get_voice_pref(user_id, character["id"]) or character["voice"]
    user_voice = request.query.get("user_voice") or None
    try:
        audio = await services.synthesize_book(user_id, character, user_voice)
    except ValueError as exc:
        return json_error(422, str(exc))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Ошибка сборки аудио-книги: %s", exc)
        return json_error(
            502,
            "Не удалось собрать аудио-книгу: сервисы синтеза не ответили. "
            "Попробуй ещё раз через минуту.",
        )
    return web.Response(body=audio, content_type="audio/mpeg")


async def api_react(request: web.Request) -> web.Response:
    """😍 Реакция на сообщение (toggle). Тело: {message_id, emoji}."""
    user_id = request["user"]["user_id"]
    data = await read_json(request)
    try:
        message_id = int(data.get("message_id") or 0)
    except (TypeError, ValueError):
        return json_error(400, "Некорректный message_id")
    emoji = (data.get("emoji") or "").strip()
    if not message_id:
        return json_error(400, "Некорректный message_id")
    if emoji not in db.REACTION_EMOJI:
        return json_error(400, "Неизвестная реакция")
    message = await db.get_message_by_id(message_id)
    if not message or message["user_id"] != user_id:
        return json_error(404, "Сообщение не найдено")
    state = await db.toggle_reaction(message_id, user_id, emoji)
    return web.json_response({"ok": True, "message_id": message_id, **state})


async def api_lore(request: web.Request) -> web.Response:
    """📌 Заметки о сюжете: GET ?character_id=N / POST {character_id, text}.
    Текст всегда попадает в системный промпт как канон истории."""
    user_id = request["user"]["user_id"]
    if request.method == "POST":
        data = await read_json(request)
        try:
            character_id = int(data.get("character_id") or 0)
        except (TypeError, ValueError):
            return json_error(400, "Некорректный character_id")
        text = (data.get("text") or "").strip()
        if not character_id:
            return json_error(400, "Некорректный character_id")
        character = await db.get_character(character_id)
        if not character:
            return json_error(404, "Персонаж не найден")
        if character["is_custom"] and character["created_by"] not in (user_id, None):
            return json_error(403, "Это не твой герой")
        await db.set_lore(user_id, character_id, text)
        return web.json_response({"ok": True, "text": text[:2000]})
    try:
        character_id = int(request.query.get("character_id", 0))
    except ValueError:
        return json_error(400, "Некорректный character_id")
    return web.json_response({"text": await db.get_lore(user_id, character_id)})


async def api_checkin(request: web.Request) -> web.Response:
    """🎁 Ежедневная отметка: раз в день продлевает стрик."""
    user_id = request["user"]["user_id"]
    streak, is_new = await db.daily_checkin(user_id)
    return web.json_response({"streak": streak, "new": is_new})


async def api_profile(request: web.Request) -> web.Response:
    """📊 Профиль: сообщения, герои, дни в игре, любимый герой, стрик."""
    user_id = request["user"]["user_id"]
    return web.json_response(await db.get_profile(user_id))


async def api_reset(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    character, _ = await load_character(request)
    if not character:
        return json_error(404, "Персонаж не найден")
    await db.reset_dialog(user_id, character["id"])
    return web.json_response({"ok": True})


async def api_message_delete(request: web.Request) -> web.Response:
    """Удалить отдельное сообщение диалога (только из СВОЕЙ истории)."""
    user_id = request["user"]["user_id"]
    try:
        message_id = int(request.query.get("id", 0))
    except ValueError:
        return json_error(400, "Некорректный id")
    if not message_id:
        return json_error(400, "Некорректный id")
    removed = await db.delete_user_message(user_id, message_id)
    if not removed:
        return json_error(404, "Сообщение не найдено")
    return web.json_response({"ok": True})


async def api_favorite_post(request: web.Request) -> web.Response:
    """Сохранить сообщение в «Сохранённое» (⭐ в чате)."""
    user_id = request["user"]["user_id"]
    data = await read_json(request)
    content = (data.get("content") or "").strip()[:8000]
    if not content:
        return json_error(400, "Пустое сообщение")
    try:
        character_id = int(data.get("character_id") or 0)
    except (TypeError, ValueError):
        character_id = 0
    role = data.get("role") if data.get("role") in ("user", "assistant") else "assistant"
    fav_id = await db.add_favorite(user_id, character_id, role, content)
    return web.json_response({"ok": True, "id": fav_id})


async def api_favorites_get(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    rows = await db.list_favorites(user_id)
    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "character_id": r["character_id"],
            "character_name": r["character_name"] or "Герой",
            "role": r["role"],
            "content": r["content"],
            "created_at": r["created_at"],
        })
    return web.json_response({"items": items})


async def api_favorite_delete(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    try:
        fav_id = int(request.query.get("id", 0))
    except ValueError:
        return json_error(400, "Некорректный id")
    removed = await db.delete_favorite(user_id, fav_id)
    if not removed:
        return json_error(404, "Сохранение не найдено")
    return web.json_response({"ok": True})


async def api_prefs_get(request: web.Request) -> web.Response:
    settings = await db.get_settings(request["user"]["user_id"])
    return web.json_response({"voice_enabled": bool(settings["voice_enabled"])})


async def api_prefs_post(request: web.Request) -> web.Response:
    user_id = request["user"]["user_id"]
    data = await read_json(request)
    await db.set_voice_enabled(user_id, bool(data.get("voice_enabled")))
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
        raw_prompt=prompt,     # исходное описание — для «📤 Поделиться героем»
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
    app = web.Application(client_max_size=16 * 1024 * 1024)  # до 8 МБ обложка
    app.middlewares.append(auth_middleware)

    app.router.add_get("/", index_handler)
    app.router.add_static("/static/", WEBAPP_DIR)

    app.router.add_get("/api/characters", api_characters)
    app.router.add_get("/api/covers", api_covers)
    app.router.add_post("/api/upload_cover", api_upload_cover)
    app.router.add_get("/api/album", api_album_get)
    app.router.add_delete("/api/album", api_album_delete)
    app.router.add_get("/api/history", api_history)
    app.router.add_post("/api/chat", api_chat)
    app.router.add_get("/api/affinity", api_affinity)
    app.router.add_get("/api/voice_pref", api_voice_pref)
    app.router.add_post("/api/voice_pref", api_voice_pref)
    app.router.add_get("/api/recent", api_recent)
    app.router.add_get("/api/search", api_search)
    app.router.add_get("/api/export", api_export)
    app.router.add_post("/api/twist", api_twist)
    app.router.add_post("/api/image", api_image)
    app.router.add_post("/api/voice", api_voice)
    app.router.add_get("/api/voice_book", api_voice_book)
    app.router.add_post("/api/react", api_react)
    app.router.add_get("/api/lore", api_lore)
    app.router.add_post("/api/lore", api_lore)
    app.router.add_post("/api/checkin", api_checkin)
    app.router.add_get("/api/profile", api_profile)
    app.router.add_post("/api/reset", api_reset)
    app.router.add_post("/api/new_character", api_new_character)
    app.router.add_post("/api/cover", api_cover)
    app.router.add_delete("/api/message", api_message_delete)
    app.router.add_post("/api/favorite", api_favorite_post)
    app.router.add_get("/api/favorites", api_favorites_get)
    app.router.add_delete("/api/favorite", api_favorite_delete)
    app.router.add_get("/api/prefs", api_prefs_get)
    app.router.add_post("/api/prefs", api_prefs_post)
    app.router.add_get("/api/persona", api_persona_get)
    app.router.add_post("/api/persona", api_persona_post)
    app.router.add_get("/api/model", api_model_get)
    app.router.add_post("/api/model", api_model_post)
    app.router.add_get("/api/health", api_health)

    return app
