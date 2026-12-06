"""Сервисный слой ролевого движка:

- сборка системного промпта (летопись + карточка + глобальные правила + персона);
- запросы к LLM через OpenRouter (openai.AsyncOpenAI) с авто-фоллбэком на
  запасные бесплатные модели;
- сжатие старых сообщений в сюжетную летопись (долгосрочная память);
- умная разбивка длинных ответов на несколько сообщений Telegram;
- генерация картинок сцен (Pollinations.ai, бесплатно);
- озвучка: edge-tts с эмоциональной просодией (темп и тон меняются по типу
  предложения — восклицания, вопросы, многоточия) и автоматическим запасным
  сервисом Google Translate TTS. Озвучивается ВСЁ сообщение: и речь, и
  действия в *звёздочках* (маркеры вырезаются, слова остаются);
- «варианты хода»: модель дописывает строку СОВЕТЫ: ... → парсер отрезает
  её от ответа и превращает в подсказки для пользователя.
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

def build_system_prompt(character, persona, summary: str, lore: str = "") -> str:
    """Собирает финальный системный промпт:

    1. сюжетная летопись (сжатая память) — всегда в начале;
    2. карточка персонажа;
    3. данные о пользователе (/persona) — подставляются вместо {{user}};
    4. 📌 заметки о сюжете пользователя (lore) — «режиссёрские указания»;
    5. ГЛОБАЛЬНЫЕ ПРАВИЛА (анти-годмоддинг + литературный стиль).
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
    lore = (lore or "").strip()
    if lore:
        parts.append(
            "📌 ЗАМЕТКИ О СЮЖЕТЕ (вписал пользователь — соблюдай их строго, "
            "это канон текущей истории):\n" + lore
        )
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
#  «Варианты хода»: строка СОВЕТЫ: в конце ответа
# ============================================================

SUGGEST_RULES = (
    "🎲 ДОПОЛНЕНИЕ К ФОРМАТУ ОТВЕТА: после основного текста ролевого ответа "
    "добавь ОДНУ завершающую строку вида:\n"
    "СОВЕТЫ: вариант 1; вариант 2; вариант 3\n"
    "где варианты — короткие (4–8 слов) подсказки возможных следующих "
    "действий или фраз СОБЕСЕДНИКА ({{user}}), а не твоего персонажа. "
    "Делай их интересными и разными по смыслу. Никаких других комментариев "
    "после этой строки не добавляй."
)

_SUGGEST_LINE_RE = re.compile(
    r"^\s*(?:СОВЕТЫ|ВАРИАНТЫ|SUGGESTIONS?)\s*[:—–-]\s*(.+)$",
    re.IGNORECASE,
)


def split_suggestions(reply: str) -> tuple:
    """Отделяет финальную строку «СОВЕТЫ: a; b; c» от текста ответа.
    Возвращает (чистый_ответ, [подсказки]). Строки без СОВЕТЫ не трогает."""
    lines = reply.rstrip().split("\n")
    for i in range(len(lines) - 1, max(len(lines) - 4, -1), -1):
        m = _SUGGEST_LINE_RE.match(lines[i])
        if not m:
            continue
        suggestions = []
        for chunk in re.split(r"[;|]", m.group(1)):
            chunk = chunk.strip().strip('"«»').strip()
            chunk = re.sub(r"^[-–—•*\d.\s]+", "", chunk).strip()
            if len(chunk) >= 3:
                suggestions.append(chunk[:60])
            if len(suggestions) == 3:
                break
        return "\n".join(lines[:i]).rstrip(), suggestions
    return reply.rstrip(), []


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


def _llm_role(role: str) -> str:
    """Роли в БД → роли OpenAI: сцена-твист читается как реплика режиссёра
    (user), остальное передаётся как есть."""
    return "user" if role in ("user", "scene") else "assistant"


async def roleplay_reply(user_id: int, character, persona, model: str,
                         extra_user: str = None):
    """Полный ролевой ход: контекст → LLM → сохранение ответа в БД.
    extra_user — невидимая реплика-инструкция ПОСЛЕ истории (для
    «⏩ Продолжить сцену»), она не сохраняется в диалог.
    Возвращает (ответ, id_сообщения_в_БД, варианты_хода)."""
    summary = await db.get_summary(user_id, character["id"])
    lore = await db.get_lore(user_id, character["id"])
    system_prompt = build_system_prompt(character, persona, summary, lore)
    system_prompt += "\n\n" + SUGGEST_RULES
    history = await db.get_recent_messages(user_id, character["id"], config.CONTEXT_LIMIT)

    messages = [{"role": "system", "content": system_prompt}] + [
        {"role": _llm_role(m["role"]), "content": m["content"]} for m in history
    ]
    if extra_user:
        messages.append({"role": "user", "content": extra_user})
    raw, _used_model = await chat_completion(messages, model)
    reply, suggestions = split_suggestions(raw)
    msg_id = await db.add_message(user_id, character["id"], "assistant", reply)
    return reply, msg_id, suggestions


# ============================================================
#  🎲 Сюжетный твист: «режиссёр» вносит неожиданный поворот
# ============================================================

TWIST_RULES = (
    "Ты — режиссёр этой ролевой истории. Придумай ОДИН неожиданный, но "
    "логичный поворот для текущей сцены (3–5 предложений, художественно, "
    "на русском). Это может быть: новое событие, чьё-то появление, находка, "
    "резкая перемена погоды или настроения, тайна прошлого героя. "
    "Пиши от третьего лица, с *действиями* в звёздочках и прямым текстом, "
    "но НЕ пиши реплик и действий за собеседника ({{user}}) — только "
    "обстоятельства и окружение. Ответ начни сразу с текста поворота, "
    "без пояснений и вступлений."
)


async def generate_twist(user_id: int, character, persona, model: str) -> int:
    """Создаёт поворот сюжета, сохраняет его в диалог ролью 'scene'
    (в чате рисуется отдельной «сценой», в промпт читается как режиссёрская
    реплика). Возвращает id сообщения-сцены."""
    summary = await db.get_summary(user_id, character["id"])
    lore = await db.get_lore(user_id, character["id"])
    parts = [
        f"История: герой {character['name']} ({{char}}) и собеседник {{user}}.",
        character["system_prompt"],
    ]
    if summary:
        parts.append("📜 ЛЕТОПИСЬ ПРОШЛЫХ СОБЫТИЙ:\n" + summary)
    if lore.strip():
        parts.append("📌 КАНОН ИСТОРИИ (от пользователя):\n" + lore.strip())
    parts.append(TWIST_RULES)
    prompt = "\n\n".join(parts)
    prompt = prompt.replace(
        "{{char}}", character["name"]
    ).replace(
        "{{user}}",
        (persona["name"] or "Путник") if persona else "Путник",
    )

    raw, _used = await chat_completion(
        [
            {"role": "system", "content": prompt},
            {"role": "user",
             "content": "Внезапный поворот сюжета для текущей сцены:"},
        ],
        model,
        max_tokens=500,
        temperature=0.9,
    )
    twist, _ = split_suggestions(raw)
    return await db.add_message(user_id, character["id"], "scene", twist[:3000])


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


def clean_for_tts(text: str, char_name: str = None) -> str:
    """Готовит сообщение к озвучке БЕЗ потери слов: убирает только
    служебные символы (*звёздочки* действий, эмодзи, подстановки {{…}}),
    но озвучивается и речь, и повествование целиком."""
    if char_name:
        text = text.replace("{{char}}", char_name)
    text = re.sub(r"\{\{\s*user\s*\}\}", "ты", text, flags=re.IGNORECASE)
    text = re.sub(r"\{\{[^}]{0,40}\}\}", " ", text)          # прочие подстановки
    text = text.replace("*", " ")                            # маркеры действий
    text = _EMOJI_RE.sub(" ", text)                          # эмодзи и значки
    text = re.sub(r"\s+", " ", text).strip(" -–— ")
    return text.strip()


# ---------------------------------------------------------------- просодия

# Каждому типу предложения — свой темп и тон: восклицания звучат энергичнее,
# вопросы — с подъёмом тона, многоточия и обрывы — тише и медленнее.
_PROSODY = {
    "excl":    {"rate": "+13%", "pitch": "+12Hz"},
    "quest":   {"rate": "+2%",  "pitch": "+9Hz"},
    "pause":   {"rate": "-12%", "pitch": "-7Hz"},
    "neutral": {"rate": "+0%",  "pitch": "+0Hz"},
}

_SENT_RE = re.compile(r"[^.!?\n]+[.!?…]*")


def classify_sentence(sentence: str) -> str:
    tail = sentence[-3:]
    if "!" in tail:
        return "excl"
    if "?" in tail:
        return "quest"
    if "…" in tail or tail[-1:] in ("—", "–", "-", ",", ";", ":"):
        return "pause"
    return "neutral"


def prosody_groups(text: str, group_limit: int = 450) -> list:
    """Режет текст на предложения и собирает подряд идущие предложения
    одного тона в группы (минимум сетевых запросов, максимум эмоций).
    Возвращает [(ключ_тона, текст_группы)]."""
    groups: list = []
    for raw in _SENT_RE.findall(text):
        sent = raw.strip()
        if not sent:
            continue
        tone = classify_sentence(sent)
        if groups and groups[-1][0] == tone and len(groups[-1][1]) + len(sent) + 1 <= group_limit:
            groups[-1] = (tone, f"{groups[-1][1]} {sent}")
        else:
            groups.append((tone, sent))
    return groups


def _hz_sum(*values: str) -> str:
    """Складывает сдвиги высоты тона вида '-22Hz' + '+12Hz' → '-10Hz'."""
    total = 0
    for v in values:
        try:
            total += int(re.sub(r"[^\d+-]", "", v or "0") or 0)
        except ValueError:
            pass
    return f"{total:+d}Hz"


def trim_for_tts(text: str, limit: int = 3800) -> str:
    """Обрезает текст до разумной длины по границе предложения."""
    if len(text) <= limit:
        return text
    cut = text[:limit]
    point = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if point > limit * 0.5:
        cut = cut[:point + 1]
    return cut.strip()


async def _edge_tts_bytes(groups: list, voice_key: str) -> bytes:
    """Синтез через edge-tts (Microsoft): каждая группа предложений — свой
    запрос со своим темпом/тоном, mp3-потоки склеиваются. При сбое сервис
    возвращает ошибку — звонящий код переходит на запасной провайдер."""
    preset = resolve_voice(voice_key)
    last_error = None
    for attempt in (1, 2):  # вторая попытка лечит разовые «затыки» сети
        parts: list = []
        try:
            for tone, chunk in groups:
                prosody = _PROSODY.get(tone, _PROSODY["neutral"])
                tmp_path = os.path.join(
                    tempfile.gettempdir(), f"rp_voice_{int(time.time() * 1000)}.mp3"
                )
                try:
                    communicate = edge_tts.Communicate(
                        chunk,
                        preset["voice"],
                        rate=prosody["rate"],
                        pitch=_hz_sum(preset["pitch"], prosody["pitch"]),
                    )
                    await asyncio.wait_for(communicate.save(tmp_path), timeout=90)
                    with open(tmp_path, "rb") as f:
                        parts.append(f.read())
                finally:
                    try:
                        os.remove(tmp_path)
                    except OSError:
                        pass
            audio = b"".join(parts)
            if len(audio) > 1000:
                return audio
            last_error = RuntimeError("edge-tts вернул пустой файл")
        except Exception as exc:  # noqa: BLE001
            last_error = exc
            logger.warning("edge-tts попытка %d не удалась: %s", attempt, exc)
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


async def _tts_bytes(speech: str, voice_key: str) -> bytes:
    """Синтезирует готовый очищенный текст в mp3-байты: edge-tts с просодией,
    при недоступности Microsoft — запасной Google Translate TTS."""
    try:
        return await _edge_tts_bytes(prosody_groups(speech), voice_key)
    except Exception as exc:  # noqa: BLE001
        logger.warning("edge-tts недоступен (%s), включаю запасной Google TTS", exc)
        return await _google_tts_bytes(speech)


async def synthesize_voice(text: str, voice_key: str, char_name: str = None,
                           out_path: str = None) -> str:
    """Синтезирует озвучку СЕГО сообщения (речь + повествование) и возвращает
    путь к mp3-файлу. Эмоции передаются просодией: темп и тон меняются от
    предложения к предложению. Основной движок — edge-tts; если Microsoft
    недоступен, автоматически включается запасной Google Translate TTS."""
    speech = clean_for_tts(text, char_name)
    if not speech:
        raise ValueError("Нечего озвучивать: сообщение пустое")
    speech = trim_for_tts(speech)
    if out_path is None:
        out_path = os.path.join(
            tempfile.gettempdir(), f"rp_voice_{int(time.time() * 1000)}.mp3"
        )

    audio = await _tts_bytes(speech, voice_key)

    with open(out_path, "wb") as f:
        f.write(audio)
    return out_path


# ============================================================
#  📖 Аудио-книга: весь диалог одним mp3
#  (голос героя — его пресет, голос автора — «male», сцены — «deep»)
# ============================================================

# Сколько последних сообщений читает аудио-книга (чтобы синтез не длился
# вечно: каждая реплика — отдельный запрос к TTS).
BOOK_MAX = 24

# Между репликами в книге — короткая пауза: 14 пустых MPEG1-фреймов
# (128 кбит/с, 44.1 кГц) ≈ 0.37 с тишины — «дыхание» диалога.
_FRAME = b"\xff\xfb\x90\x00" + b"\x00" * 413        # 417-байтовый пустой фрейм
_PAUSE_MP3 = _FRAME * 14


def build_book_segments(messages: list, character_voice: str) -> list:
    """Диалог → [(voice_key, текст_реплики)] для аудио-книги.
    user → голос автора («male»), assistant → голос героя,
    scene → голос рассказчика («deep»). Пустые реплики отбрасываются."""
    segments = []
    for m in messages:
        speech = clean_for_tts(m["content"], None)
        if not speech:
            continue
        if m["role"] == "user":
            voice = "male"                          # голос автора
        elif m["role"] == "scene":
            voice = "deep"                          # голос рассказчика
        else:
            voice = character_voice                 # голос героя
        segments.append((voice, trim_for_tts(speech, 1200)))
    return segments


async def synthesize_book(user_id: int, character, user_voice: str = None) -> bytes:
    """Собирает аудио-книгу диалога: последние BOOK_MAX реплик читаются
    ПО ОЧЕРЕДИ разными голосами (герой — своим, автор — «male», сцены —
    «deep») и склеиваются в один mp3. Возвращает байты аудио."""
    rows = await db.get_recent_messages(user_id, character["id"], BOOK_MAX)
    if not rows:
        raise ValueError("Пока нечего читать: диалог пуст")
    segments = build_book_segments(rows, character["voice"])
    if user_voice:
        segments = [
            (user_voice if v == "male" else v, t) for v, t in segments
        ]
    if not segments:
        raise ValueError("Нечего озвучивать: все реплики пустые")

    parts: list = []
    for i, (voice, speech) in enumerate(segments):
        audio = await _tts_bytes(speech, voice)
        parts.append(audio)
        if i < len(segments) - 1:
            parts.append(_PAUSE_MP3)
        logger.info("Аудио-книга: сегмент %d/%d (%s) готов", i + 1, len(segments), voice)
    return b"".join(parts)
