"""Сервисный слой ролевого движка:

- сборка системного промпта (летопись + карточка + глобальные правила + персона);
- запросы к LLM через OpenRouter (openai.AsyncOpenAI) с авто-фоллбэком на
  запасные бесплатные модели;
- сжатие старых сообщений в сюжетную летопись (долгосрочная память);
- умная разбивка длинных ответов на несколько сообщений Telegram;
- генерация картинок сцен (Pollinations.ai, бесплатно);
- озвучка прямой речи: edge-tts с автоматическим запасным сервисом
  Google Translate TTS; перед синтезом вырезается всё, что заключено
  в *звёздочках*.
"""
import asyncio
import logging
import os
import re
import tempfile
import time
from urllib.parse import quote

import aiohttp
import edge_tts
from openai import AsyncOpenAI

import config
import database as db
from seed_data import GLOBAL_RULES

logger = logging.getLogger(__name__)

# Один клиент, направленный на OpenRouter (API совместим с OpenAI).
_llm = AsyncOpenAI(
    base_url=config.OPENROUTER_BASE_URL,
    api_key=config.OPENROUTER_API_KEY or "missing-key",
    timeout=180.0,
    default_headers={
        "HTTP-Referer": config.OPENROUTER_SITE_URL,
        "X-Title": config.OPENROUTER_APP_NAME,
    },
)

THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


# ============================================================
#  Промпты и контекст
# ============================================================

def build_system_prompt(character, persona, summary: str) -> str:
    """Собирает финальный системный промпт:

    1. сюжетная летопись (сжатая память) — всегда в начале;
    2. карточка персонажа;
    3. данные о пользователе (/persona) — подставляются вместо {{user}};
    4. ГЛОБАЛЬНЫЕ ПРАВИЛА (анти-годмоддинг + литературный стиль).
    """
    user_name = (persona["name"] or "").strip() if persona else ""
    user_name = user_name or "Путник"

    parts = []
    if summary:
        parts.append(
            "📜 СЮЖЕТНАЯ ЛЕТОПИСЬ (сжатая память о предыдущих событиях "
            "вашего диалога):\n" + summary
        )
    parts.append(
        f"Ты играешь роль персонажа по имени {character['name']} ({{char}}).\n\n"
        + character["system_prompt"]
    )
    if persona and (persona["appearance"] or persona["personality"]):
        persona_lines = ["👤 ДАННЫЕ О СОБЕСЕДНИКЕ ({{user}}):",
                         f"Имя: {user_name}"]
        if persona["appearance"]:
            persona_lines.append(f"Внешность: {persona['appearance']}")
        if persona["personality"]:
            persona_lines.append(f"Характер: {persona['personality']}")
        parts.append("\n".join(persona_lines))
    parts.append(GLOBAL_RULES)

    prompt = "\n\n".join(parts)
    return prompt.replace("{{char}}", character["name"]).replace("{{user}}", user_name)


def build_custom_system_prompt(name: str, fandom: str, description: str) -> str:
    """Карточка системного промпта для персонажа, созданного пользователем
    (Mini App → «Создать героя»). Глобальные правила (анти-годмоддинг,
    литературный стиль) добавляются автоматически в build_system_prompt."""
    return (
        f"Ты играешь роль персонажа по имени {name} из вселенной «{fandom}».\n\n"
        f"ОПИСАНИЕ ПЕРСОНАЖА (придерживайся его точно):\n{description}\n\n"
        "Раскрывай характер, манеру речи и мир персонажа детально и атмосферно. "
        "Действуй и говори только от лица своего персонажа и окружения."
    )


def clean_llm_output(text: str) -> str:
    """Убирает блоки размышлений <think>…</think>, которые пишут некоторые
    бесплатные модели, и лишние пробелы."""
    text = THINK_RE.sub("", text)
    return text.strip()


# ============================================================
#  LLM: OpenRouter с фоллбэком на запасные модели
# ============================================================

async def chat_completion(messages: list, model: str,
                          max_tokens: int = None, temperature: float = None):
    """Запрос к OpenRouter. При ошибке/лимите основной модели автоматически
    пробует запасные бесплатные. Возвращает (текст, использованная_модель)."""
    max_tokens = max_tokens or config.MAX_TOKENS
    temperature = config.TEMPERATURE if temperature is None else temperature

    models = [model] + [m for m in config.FALLBACK_MODELS if m != model]
    last_error = None
    for m in models:
        try:
            response = await _llm.chat.completions.create(
                model=m,
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature,
            )
            content = (response.choices[0].message.content or "").strip()
            if content:
                return clean_llm_output(content), m
            last_error = RuntimeError("модель вернула пустой ответ")
            logger.warning("Модель %s вернула пустой ответ", m)
        except Exception as exc:  # noqa: BLE001 — пробуем следующую модель
            last_error = exc
            logger.warning("Модель %s недоступна: %s", m, exc)
            await asyncio.sleep(1)
    raise RuntimeError(f"Все модели недоступны: {last_error}")


async def roleplay_reply(user_id: int, character, persona, model: str) -> str:
    """Полный ролевой ход: контекст → LLM → сохранение ответа в БД."""
    summary = await db.get_summary(user_id, character["id"])
    system_prompt = build_system_prompt(character, persona, summary)
    history = await db.get_recent_messages(user_id, character["id"], config.CONTEXT_LIMIT)

    messages = [{"role": "system", "content": system_prompt}] + [
        {"role": m["role"], "content": m["content"]} for m in history
    ]
    reply, _used_model = await chat_completion(messages, model)
    await db.add_message(user_id, character["id"], "assistant", reply)
    return reply


# ============================================================
#  Долгосрочная память: сжатие старых сообщений в летопись
# ============================================================

async def maybe_compress_memory(user_id: int, character_id: int, character_name: str) -> None:
    """Если сообщений в диалоге больше CONTEXT_LIMIT, самые старые
    COMPRESS_CHUNK сообщений сжимаются запросом к LLM в краткую выжимку,
    дописываются в сюжетную летопись (summary) и удаляются из активного окна.
    Запускается как фоновая задача — ответ пользователю не ждёт её."""
    total = await db.count_messages(user_id, character_id)
    if total <= config.CONTEXT_LIMIT:
        return

    old = await db.get_oldest_messages(user_id, character_id, config.COMPRESS_CHUNK)
    if not old:
        return

    transcript = "\n".join(
        ("Пользователь" if m["role"] == "user" else character_name) + ": " + m["content"]
        for m in old
    )
    prompt = (
        f"Ты — редактор сюжетных летописей ролевой игры с персонажем {character_name}.\n"
        "Сожми приведённый фрагмент диалога в краткую летопись (5–8 предложений):\n"
        "ключевые события, решения, новые факты, изменения отношений и места действия.\n"
        "Только факты, без воды, на русском языке.\n\n"
        f"ФРАГМЕНТ ДИАЛОГА:\n{transcript}"
    )
    try:
        addition, _ = await chat_completion(
            [{"role": "user", "content": prompt}],
            model=config.LLM_MODEL,
            max_tokens=600,
            temperature=0.3,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Сжатие летописи не удалось (сообщения сохранены): %s", exc)
        return  # сообщения не удаляем — попробуем в следующий ход

    await db.append_summary(user_id, character_id, addition[:2000])
    await db.delete_messages_by_ids([m["id"] for m in old])
    logger.info("Летопись дополнена: сжато %d сообщений (пару %s/%s)",
                len(old), user_id, character_id)


# ============================================================
#  Умная разбивка длинных ответов (лимит Telegram 4096 символов)
# ============================================================

_SEP_PARAGRAPH = re.compile(r"(\n\s*\n)")
_SEP_LINE = re.compile(r"(\n)")
_SEP_SENTENCE = re.compile(r"([.!?…]+[»\"']*\s+)")
_SEP_WORD = re.compile(r"(\s+)")


def _split_by(text: str, regex, limit: int):
    """Режет текст по разделителю, СОХРАНЯЯ его на стыках кусков.
    Возвращает None, если какой-то отдельный кусок всё ещё длиннее limit
    (нужен более мелкий разделитель)."""
    tokens = regex.split(text)          # [кусок, разделитель, кусок, ...]
    parts: list = []
    buffer = ""
    i = 0
    while i < len(tokens):
        piece = tokens[i]
        sep = tokens[i + 1] if i + 1 < len(tokens) else ""
        if len(piece) > limit:
            return None
        candidate = buffer + sep + piece if buffer else piece
        if len(candidate) <= limit:
            buffer = candidate
        else:
            # Перенос: разделитель прикрепляем к концу сбрасываемой части,
            # чтобы не потерять точку/абзац на стыке сообщений.
            if buffer.strip():
                parts.append((buffer + sep).rstrip(" "))
            buffer = piece
        i += 2
    if buffer.strip():
        parts.append(buffer.rstrip(" "))
    return parts or None


def split_for_telegram(text: str, limit: int = None) -> list:
    """Делит ответ на части, которые точно влезут в одно сообщение Telegram:
    сначала по абзацам, затем по строкам, по предложениям, по словам.
    Бот никогда не упадёт с ошибкой «Message is too long»."""
    limit = limit or config.TELEGRAM_MSG_LIMIT
    text = text.replace("\r\n", "\n").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]

    for regex in (_SEP_PARAGRAPH, _SEP_LINE, _SEP_SENTENCE, _SEP_WORD):
        parts = _split_by(text, regex, limit)
        if parts:
            return parts

    # Совсем без пробелов (экзотика) — жёсткое деление.
    return [text[i:i + limit] for i in range(0, len(text), limit)]


# ============================================================
#  Картинки сцен: Pollinations.ai (бесплатно, без ключа)
# ============================================================

def build_scene_image_url(appearance_prompt: str, seed: int = None) -> str:
    """URL картинки сцены/аватарки у Pollinations.ai (бесплатно, без ключа).

    seed — фиксированное зерно: один и тот же seed даёт стабильную
    картинку (используется для аватарок карточек персонажей)."""
    prompt = (
        f"{appearance_prompt}, cinematic scene, dramatic lighting, "
        "highly detailed, best quality, sharp focus"
    )
    url = config.IMAGE_BASE_URL.format(prompt=quote(prompt, safe=""))
    if seed is not None:
        url += f"&seed={int(seed)}"
    return url


async def generate_scene_image(appearance_prompt: str) -> bytes:
    """Скачивает картину сцены с Pollinations.ai и возвращает байты JPEG/PNG."""
    url = build_scene_image_url(appearance_prompt)
    timeout = aiohttp.ClientTimeout(total=180)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            data = await response.read()
            if len(data) < 1024:
                raise RuntimeError("Pollinations вернул пустую картинку")
            return data


# ============================================================
#  Озвучка: edge-tts (Microsoft) + запасной сервис Google,
#  только прямая речь
# ============================================================

# Голосовые пресеты из Mini App: Мужской / Женский / Глубокий / Звонкий.
VOICE_PRESETS = {
    "male":   {"voice": "ru-RU-DmitryNeural",  "pitch": "+0Hz"},
    "female": {"voice": "ru-RU-SvetlanaNeural", "pitch": "+0Hz"},
    "deep":   {"voice": "ru-RU-DmitryNeural",  "pitch": "-22Hz"},
    "bright": {"voice": "ru-RU-SvetlanaNeural", "pitch": "+18Hz"},
}


def resolve_voice(voice_key: str) -> dict:
    """Ключ пресета ('male'|'female'|'deep'|'bright') → параметры edge-tts.
    Старые значения (полное имя голоса) тоже поддерживаются."""
    key = (voice_key or "").strip()
    if key in VOICE_PRESETS:
        return VOICE_PRESETS[key]
    if key:  # совместимость: в БД может лежать имя голоса целиком
        return {"voice": key, "pitch": "+0Hz"}
    return VOICE_PRESETS["male"]


_EMOJI_RE = re.compile(r"[^\w\s.,!?;:\-—–«»\"'()…]+", flags=re.UNICODE)


def extract_direct_speech(text: str) -> str:
    """Вырезает всё внутри *звёздочек* (описания действий) — озвучивается
    только прямая речь. Заодно убирает эмодзи и лишние пробелы."""
    speech = re.sub(r"\*[\s\S]*?\*", " ", text)   # вырезаем *действия*
    speech = speech.replace("*", "")              # на случай одиночной звёздочки
    speech = _EMOJI_RE.sub(" ", speech)
    speech = re.sub(r"\s+", " ", speech).strip(" -–—")
    return speech.strip()


def trim_for_tts(text: str, limit: int = 3800) -> str:
    """Обрезает текст до разумной длины по границе предложения."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    point = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if point > limit * 0.5:
        cut = cut[:point + 1]
    return cut.strip()


async def _edge_tts_bytes(speech: str, voice_key: str) -> bytes:
    """Синтез через edge-tts (Microsoft). При сбое сервис возвращает ошибку —
    звонящий код переходит на запасной провайдер."""
    preset = resolve_voice(voice_key)
    last_error = None
    for attempt in (1, 2):  # вторая попытка лечит разовые «затыки» сети
        tmp_path = os.path.join(
            tempfile.gettempdir(), f"rp_voice_{int(time.time() * 1000)}.mp3"
        )
        try:
            communicate = edge_tts.Communicate(
                speech, preset["voice"], pitch=preset["pitch"]
            )
            await asyncio.wait_for(communicate.save(tmp_path), timeout=90)
            with open(tmp_path, "rb") as f:
                audio = f.read()
            if len(audio) > 1000:
                return audio
            last_error = RuntimeError("edge-tts вернул пустой файл")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("edge-tts попытка %d не удалась: %s", attempt, exc)
        finally:
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        await asyncio.sleep(1)
    raise last_error or RuntimeError("edge-tts недоступен")


def _split_for_google(text: str, limit: int = 190) -> list:
    """Режет текст на куски ≤ limit символов по границам слов
    (лимит Google Translate TTS)."""
    words, chunks, current = text.split(), [], ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > limit and current:
            chunks.append(current)
            current = word
        else:
            current = candidate
    if current:
        chunks.append(current)
    return chunks


async def _google_tts_bytes(speech: str) -> bytes:
    """Запасной синтез через публичный Google Translate TTS (без ключа).
    Текст режется на куски ≤190 символов, mp3-потоки склеиваются."""
    timeout = aiohttp.ClientTimeout(total=30)
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
    audio = b""
    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        for chunk in _split_for_google(speech):
            async with session.get(
                "https://translate.google.com/translate_tts",
                params={"ie": "UTF-8", "q": chunk, "tl": "ru", "client": "tw-ob"},
            ) as response:
                if response.status != 200:
                    raise RuntimeError(f"Google TTS ответил {response.status}")
                audio += await response.read()
    if len(audio) < 1000:
        raise RuntimeError("Google TTS вернул пустой файл")
    return audio


async def synthesize_voice(text: str, voice_key: str, out_path: str = None) -> str:
    """Синтезирует озвучку прямой речи и возвращает путь к mp3-файлу.

    Основной движок — edge-tts; если Microsoft недоступен (сеть провайдера,
    устаревшая библиотека, блокировки), автоматически включается запасной
    сервис Google Translate TTS."""
    speech = extract_direct_speech(text)
    if not speech:
        raise ValueError("В ответе нет прямой речи для озвучки")
    speech = trim_for_tts(speech)
    if out_path is None:
        out_path = os.path.join(
            tempfile.gettempdir(), f"rp_voice_{int(time.time() * 1000)}.mp3"
        )

    try:
        audio = await _edge_tts_bytes(speech, voice_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("edge-tts недоступен (%s), включаю запасной Google TTS", exc)
        audio = await _google_tts_bytes(speech)

    with open(out_path, "wb") as f:
        f.write(audio)
    return out_path
