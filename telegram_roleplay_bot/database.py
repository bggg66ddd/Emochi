"""Слой доступа к данным: aiosqlite, файл database.db.

Таблицы:
- characters    — карточки персонажей (стартовые + созданные пользователями);
- messages      — история ролевых диалогов (пара user_id + character_id);
- dialogs       — сюжетная летопись (summary) для пары user_id + character_id;
- personas      — «кто я в ролевой» (/persona): имя, внешность, характер;
- user_settings — активный персонаж, модель LLM, авто-озвучка;
- album         — «Альбом» (как в Emochi): фото сцен, сгенерированные в чатах;
- favorites     — «Сохранённое»: сообщения, отмеченные ⭐ в чате;
- affinity      — ❤️ близость с героем (очки за живые ходы + уровни);
- voice_prefs   — 🎙 голос, выбранный пользователем для конкретного героя;
- reactions     — 😍 реакции на сообщения (по одной от пользователя на эмодзи);
- lore_notes    — 📌 заметки о сюжете, которые пользователь вписывает сам
                  (всегда попадают в промпт LLM — «режиссёрские указания»).

Все функции асинхронные. Используется одно постоянное соединение —
aiosqlite сериализует операции внутри себя, поэтому фоновые задачи
(сжатие летописи) безопасно работают параллельно с ответами бота.
"""
import aiosqlite

from config import DB_PATH
from seed_data import SEED_COVERS

_db: aiosqlite.Connection = None  # type: ignore[assignment]

SCHEMA = """
CREATE TABLE IF NOT EXISTS characters (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    fandom TEXT NOT NULL,
    system_prompt TEXT NOT NULL,
    appearance_prompt TEXT NOT NULL DEFAULT '',
    greeting TEXT NOT NULL DEFAULT '',
    voice TEXT NOT NULL DEFAULT 'ru-RU-DmitryNeural',
    cover TEXT NOT NULL DEFAULT '',
    is_custom INTEGER NOT NULL DEFAULT 0,
    created_by INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    role TEXT NOT NULL,               -- 'user' | 'assistant'
    content TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_messages_pair ON messages (user_id, character_id, id);

CREATE TABLE IF NOT EXISTS dialogs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (user_id, character_id)
);

CREATE TABLE IF NOT EXISTS personas (
    user_id INTEGER PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    appearance TEXT NOT NULL DEFAULT '',
    personality TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS user_settings (
    user_id INTEGER PRIMARY KEY,
    current_character_id INTEGER,
    model TEXT,                        -- NULL → берётся LLM_MODEL из .env
    voice_enabled INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS album (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    url TEXT NOT NULL,                 -- ссылка на фото сцены (Pollinations)
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_album_user ON album (user_id, id);

CREATE TABLE IF NOT EXISTS favorites (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    role TEXT NOT NULL DEFAULT 'assistant',
    content TEXT NOT NULL,             -- текст сохранённого сообщения
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_fav_user ON favorites (user_id, id);

CREATE TABLE IF NOT EXISTS affinity (
    user_id INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    points INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, character_id)
);

CREATE TABLE IF NOT EXISTS voice_prefs (
    user_id INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    voice TEXT NOT NULL,
    PRIMARY KEY (user_id, character_id)
);

CREATE TABLE IF NOT EXISTS reactions (
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    emoji TEXT NOT NULL,
    PRIMARY KEY (message_id, user_id)
);

CREATE TABLE IF NOT EXISTS lore_notes (
    user_id INTEGER NOT NULL,
    character_id INTEGER NOT NULL,
    text TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (user_id, character_id)
);
"""


async def init_db() -> None:
    global _db
    _db = await aiosqlite.connect(DB_PATH)
    _db.row_factory = aiosqlite.Row
    await _db.execute("PRAGMA journal_mode=WAL")
    await _db.executescript(SCHEMA)
    # Миграция для баз, созданных старой версией (без cover / raw_prompt).
    cur = await _db.execute("PRAGMA table_info(characters)")
    columns = {row[1] for row in await cur.fetchall()}
    await cur.close()
    if "cover" not in columns:
        await _db.execute(
            "ALTER TABLE characters ADD COLUMN cover TEXT NOT NULL DEFAULT ''"
        )
    if "raw_prompt" not in columns:
        await _db.execute(
            "ALTER TABLE characters ADD COLUMN raw_prompt TEXT NOT NULL DEFAULT ''"
        )
    # Миграция user_settings для ежедневного стрика (старые БД без колонок).
    cur = await _db.execute("PRAGMA table_info(user_settings)")
    us_columns = {row[1] for row in await cur.fetchall()}
    await cur.close()
    if "checkin_date" not in us_columns:
        await _db.execute(
            "ALTER TABLE user_settings ADD COLUMN checkin_date TEXT NOT NULL DEFAULT ''"
        )
    if "checkin_streak" not in us_columns:
        await _db.execute(
            "ALTER TABLE user_settings ADD COLUMN checkin_streak INTEGER NOT NULL DEFAULT 0"
        )
    # Привязать стартовым персонажам их обложки (idempotent: только пустые).
    for name, cover_file in SEED_COVERS.items():
        await _db.execute(
            "UPDATE characters SET cover = ? WHERE name = ?"
            " AND (cover IS NULL OR cover = '')",
            (cover_file, name),
        )
    await _db.commit()


async def close_db() -> None:
    if _db is not None:
        await _db.close()


# ------------------------------------------------------------------ низкоуровневые помощники

async def _fetchall(query: str, params: tuple = ()) -> list:
    cur = await _db.execute(query, params)
    rows = await cur.fetchall()
    await cur.close()
    return rows


async def _fetchone(query: str, params: tuple = ()):
    cur = await _db.execute(query, params)
    row = await cur.fetchone()
    await cur.close()
    return row


async def _execute(query: str, params: tuple = ()) -> int:
    cur = await _db.execute(query, params)
    await _db.commit()
    return cur.lastrowid


# ------------------------------------------------------------------ персонажи

async def characters_count() -> int:
    row = await _fetchone("SELECT COUNT(*) AS c FROM characters")
    return row["c"]


async def add_character(
    name: str,
    fandom: str,
    system_prompt: str,
    appearance_prompt: str = "",
    greeting: str = "",
    voice: str = "ru-RU-DmitryNeural",
    cover: str = "",
    is_custom: bool = False,
    created_by: int = None,
    raw_prompt: str = "",
) -> int:
    return await _execute(
        "INSERT INTO characters (name, fandom, system_prompt, appearance_prompt,"
        " greeting, voice, cover, is_custom, created_by, raw_prompt)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (name, fandom, system_prompt, appearance_prompt, greeting, voice,
         cover, int(is_custom), created_by, raw_prompt),
    )


async def set_cover(character_id: int, cover_file: str) -> None:
    """Обновить обложку персонажа (имя файла из webapp/covers)."""
    await _execute(
        "UPDATE characters SET cover = ? WHERE id = ?", (cover_file, character_id)
    )


# ------------------------------------------------------------------ альбом фото сцен

async def add_album_image(user_id: int, character_id: int, url: str) -> int:
    return await _execute(
        "INSERT INTO album (user_id, character_id, url) VALUES (?, ?, ?)",
        (user_id, character_id, url),
    )


async def list_album(user_id: int, limit: int = 200) -> list:
    """Фотоальбом пользователя: картинки + имя/обложка персонажа."""
    return await _fetchall(
        "SELECT a.id, a.character_id, a.url, a.created_at,"
        " c.name AS character_name, c.cover AS cover"
        " FROM album a LEFT JOIN characters c ON c.id = a.character_id"
        " WHERE a.user_id = ? ORDER BY a.id DESC LIMIT ?",
        (user_id, limit),
    )


async def delete_album_image(user_id: int, image_id: int) -> bool:
    cur = await _db.execute(
        "DELETE FROM album WHERE id = ? AND user_id = ?", (image_id, user_id)
    )
    await _db.commit()
    return cur.rowcount > 0


# ------------------------------------------------------------------ сохранённые сообщения

async def add_favorite(user_id: int, character_id: int, role: str, content: str) -> int:
    return await _execute(
        "INSERT INTO favorites (user_id, character_id, role, content)"
        " VALUES (?, ?, ?, ?)",
        (user_id, character_id, role, content),
    )


async def list_favorites(user_id: int, limit: int = 300) -> list:
    """Сохранённые сообщения с именем и обложкой героя."""
    return await _fetchall(
        "SELECT f.id, f.character_id, f.role, f.content, f.created_at,"
        " c.name AS character_name, c.cover AS cover"
        " FROM favorites f LEFT JOIN characters c ON c.id = f.character_id"
        " WHERE f.user_id = ? ORDER BY f.id DESC LIMIT ?",
        (user_id, limit),
    )


async def delete_favorite(user_id: int, fav_id: int) -> bool:
    cur = await _db.execute(
        "DELETE FROM favorites WHERE id = ? AND user_id = ?", (fav_id, user_id)
    )
    await _db.commit()
    return cur.rowcount > 0


# ------------------------------------------------------------------ ❤️ близость (Affinity)

# Уровни близости, как шкала отношений в Emochi: чем больше живых ходов,
# тем теплее отношения. (порог, название)
AFFINITY_LEVELS = [
    (0,    "Знакомый"),
    (60,   "Приятель"),
    (180,  "Товарищ"),
    (400,  "Друг"),
    (800,  "Близкий друг"),
    (1500, "Лучший друг"),
    (2600, "Родственная душа"),
]


def affinity_level(points: int):
    """(название_уровня, порог_уровня, порог_следующего_или_None)."""
    current = AFFINITY_LEVELS[0]
    nxt = None
    for threshold, name in AFFINITY_LEVELS:
        if points >= threshold:
            current = (threshold, name)
        elif nxt is None:
            nxt = threshold
    return current[1], current[0], nxt


async def add_affinity(user_id: int, character_id: int, delta: int) -> int:
    """Начисляет очки близости и возвращает новое значение."""
    await _execute(
        "INSERT INTO affinity (user_id, character_id, points) VALUES (?, ?, ?)"
        " ON CONFLICT (user_id, character_id)"
        " DO UPDATE SET points = points + excluded.points,"
        " updated_at = datetime('now')",
        (user_id, character_id, delta),
    )
    row = await _fetchone(
        "SELECT points FROM affinity WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    return row["points"] if row else delta


async def get_affinity(user_id: int, character_id: int) -> dict:
    """Очки близости + количество сообщений в паре (для статистики)."""
    row = await _fetchone(
        "SELECT points FROM affinity WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    points = row["points"] if row else 0
    counted = await _fetchone(
        "SELECT COUNT(*) AS n FROM messages WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    level_name, level_at, next_at = affinity_level(points)
    return {
        "points": points,
        "level": level_name,
        "level_at": level_at,
        "next_at": next_at,
        "progress": (
            min(1.0, (points - level_at) / (next_at - level_at))
            if next_at else 1.0
        ),
        "messages": counted["n"] if counted else 0,
    }


# ------------------------------------------------------------------ 🎙 голос для любого героя

async def set_voice_pref(user_id: int, character_id: int, voice: str) -> None:
    await _execute(
        "INSERT INTO voice_prefs (user_id, character_id, voice) VALUES (?, ?, ?)"
        " ON CONFLICT (user_id, character_id) DO UPDATE SET voice = excluded.voice",
        (user_id, character_id, voice),
    )


async def get_voice_pref(user_id: int, character_id: int):
    row = await _fetchone(
        "SELECT voice FROM voice_prefs WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    return row["voice"] if row else None


# ------------------------------------------------------------------ 📜 недавние чаты + поиск

async def list_recent_dialogs(user_id: int, limit: int = 6) -> list:
    """Последние чаты пользователя: герой, последнее сообщение, время."""
    return await _fetchall(
        "SELECT m.character_id, c.name AS character_name, c.cover AS cover,"
        " m.role AS role, m.content AS content, m.created_at AS created_at,"
        " MAX(m.id) AS last_id"
        " FROM messages m JOIN characters c ON c.id = m.character_id"
        " WHERE m.user_id = ? GROUP BY m.character_id"
        " ORDER BY last_id DESC LIMIT ?",
        (user_id, limit),
    )


async def search_messages(user_id: int, character_id: int, q: str, limit: int = 30) -> list:
    """Поиск по тексту сообщений диалога (свежие — первыми)."""
    like = f"%{q}%"
    return await _fetchall(
        "SELECT id, role, content, created_at FROM messages"
        " WHERE user_id = ? AND character_id = ? AND content LIKE ?"
        " ORDER BY id DESC LIMIT ?",
        (user_id, character_id, like, limit),
    )


async def count_pair_messages(user_id: int, character_id: int) -> int:
    row = await _fetchone(
        "SELECT COUNT(*) AS n FROM messages WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    return row["n"] if row else 0


async def get_character(character_id: int):
    return await _fetchone("SELECT * FROM characters WHERE id = ?", (character_id,))


async def list_characters(fandom: str = None, mine_for: int = None) -> list:
    """Персонажи для меню /heroes: все / по фандому / только свои."""
    if mine_for is not None:
        return await _fetchall(
            "SELECT * FROM characters WHERE is_custom = 1 AND created_by = ?"
            " ORDER BY id DESC", (mine_for,)
        )
    if fandom:
        return await _fetchall(
            "SELECT * FROM characters WHERE fandom = ? ORDER BY is_custom, name",
            (fandom,),
        )
    return await _fetchall("SELECT * FROM characters ORDER BY is_custom, name")


async def get_fandoms() -> list:
    rows = await _fetchall("SELECT DISTINCT fandom FROM characters ORDER BY fandom")
    return [r["fandom"] for r in rows]


# ------------------------------------------------------------------ сообщения диалога

async def add_message(user_id: int, character_id: int, role: str, content: str) -> int:
    return await _execute(
        "INSERT INTO messages (user_id, character_id, role, content) VALUES (?, ?, ?, ?)",
        (user_id, character_id, role, content),
    )


async def get_recent_messages(user_id: int, character_id: int, limit: int = 40) -> list:
    """Последние `limit` сообщений в хронологическом порядке (старые → новые)."""
    return await _fetchall(
        "SELECT * FROM (SELECT * FROM messages WHERE user_id = ? AND character_id = ?"
        " ORDER BY id DESC LIMIT ?) ORDER BY id ASC",
        (user_id, character_id, limit),
    )


async def count_messages(user_id: int, character_id: int) -> int:
    row = await _fetchone(
        "SELECT COUNT(*) AS c FROM messages WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    return row["c"]


async def get_oldest_messages(user_id: int, character_id: int, limit: int) -> list:
    return await _fetchall(
        "SELECT * FROM messages WHERE user_id = ? AND character_id = ?"
        " ORDER BY id ASC LIMIT ?",
        (user_id, character_id, limit),
    )


async def delete_messages_by_ids(ids: list) -> None:
    if not ids:
        return
    placeholders = ",".join("?" * len(ids))
    await _execute(f"DELETE FROM messages WHERE id IN ({placeholders})", tuple(ids))


async def get_last_message(user_id: int, character_id: int, role: str = None):
    if role:
        return await _fetchone(
            "SELECT * FROM messages WHERE user_id = ? AND character_id = ? AND role = ?"
            " ORDER BY id DESC LIMIT 1",
            (user_id, character_id, role),
        )
    return await _fetchone(
        "SELECT * FROM messages WHERE user_id = ? AND character_id = ?"
        " ORDER BY id DESC LIMIT 1",
        (user_id, character_id),
    )


async def delete_last_assistant_message(user_id: int, character_id: int) -> bool:
    """Удаляет последний ответ персонажа (для 🔄 Перегенерировать)."""
    row = await get_last_message(user_id, character_id, role="assistant")
    if not row:
        return False
    await _execute("DELETE FROM messages WHERE id = ?", (row["id"],))
    return True


async def delete_user_message(user_id: int, message_id: int) -> bool:
    """Удалить одно сообщение диалога (только своё — проверка по user_id)."""
    cur = await _db.execute(
        "DELETE FROM messages WHERE id = ? AND user_id = ?", (message_id, user_id)
    )
    await _db.commit()
    return cur.rowcount > 0


async def get_message_by_id(message_id: int):
    return await _fetchone("SELECT * FROM messages WHERE id = ?", (message_id,))


async def reset_dialog(user_id: int, character_id: int) -> None:
    """Сброс диалога и сюжетной летописи (/reset)."""
    await _execute(
        "DELETE FROM messages WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    await _execute(
        "DELETE FROM dialogs WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )


# ------------------------------------------------------------------ сюжетная летопись

async def get_summary(user_id: int, character_id: int) -> str:
    await _execute(
        "INSERT OR IGNORE INTO dialogs (user_id, character_id) VALUES (?, ?)",
        (user_id, character_id),
    )
    row = await _fetchone(
        "SELECT summary FROM dialogs WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    return row["summary"] or ""


async def append_summary(user_id: int, character_id: int, addition: str) -> None:
    current = await get_summary(user_id, character_id)
    new_summary = (current + "\n" + addition).strip() if current else addition.strip()
    await _execute(
        "UPDATE dialogs SET summary = ?, updated_at = datetime('now')"
        " WHERE user_id = ? AND character_id = ?",
        (new_summary, user_id, character_id),
    )


# ------------------------------------------------------------------ персона пользователя

async def get_persona(user_id: int):
    return await _fetchone("SELECT * FROM personas WHERE user_id = ?", (user_id,))


async def save_persona(user_id: int, name: str, appearance: str, personality: str) -> None:
    await _execute(
        "INSERT OR REPLACE INTO personas (user_id, name, appearance, personality)"
        " VALUES (?, ?, ?, ?)",
        (user_id, name, appearance, personality),
    )


# ------------------------------------------------------------------ настройки пользователя

async def get_settings(user_id: int):
    await _execute("INSERT OR IGNORE INTO user_settings (user_id) VALUES (?)", (user_id,))
    return await _fetchone("SELECT * FROM user_settings WHERE user_id = ?", (user_id,))


async def set_current_character(user_id: int, character_id: int) -> None:
    await _execute(
        "UPDATE user_settings SET current_character_id = ? WHERE user_id = ?",
        (character_id, user_id),
    )


async def set_model(user_id: int, model: str = None) -> None:
    await _execute(
        "UPDATE user_settings SET model = ? WHERE user_id = ?",
        (model, user_id),
    )


async def toggle_voice(user_id: int) -> bool:
    settings = await get_settings(user_id)
    new_value = 0 if settings["voice_enabled"] else 1
    await _execute(
        "UPDATE user_settings SET voice_enabled = ? WHERE user_id = ?",
        (new_value, user_id),
    )
    return bool(new_value)


async def set_voice_enabled(user_id: int, enabled: bool) -> None:
    """Автоозвучка ответов (Mini App → Настройки)."""
    await _execute(
        "UPDATE user_settings SET voice_enabled = ? WHERE user_id = ?",
        (1 if enabled else 0, user_id),
    )


# ------------------------------------------------------------------ 😍 реакции на сообщения

# Разрешённые эмодзи-реакции (как в мессенджерах).
REACTION_EMOJI = ["❤️", "🔥", "😂", "😮", "👍", "😢"]


async def toggle_reaction(message_id: int, user_id: int, emoji: str) -> dict:
    """Ставит/снимает реакцию. Возвращает состояние эмодзи на сообщении."""
    row = await _fetchone(
        "SELECT emoji FROM reactions WHERE message_id = ? AND user_id = ?",
        (message_id, user_id),
    )
    if row and row["emoji"] == emoji:
        await _execute(
            "DELETE FROM reactions WHERE message_id = ? AND user_id = ?",
            (message_id, user_id),
        )
    else:
        # одна реакция от пользователя на сообщение: заменяем
        await _execute(
            "INSERT INTO reactions (message_id, user_id, emoji) VALUES (?, ?, ?)"
            " ON CONFLICT (message_id, user_id) DO UPDATE SET emoji = excluded.emoji",
            (message_id, user_id, emoji),
        )
    return await get_message_reactions(message_id, user_id)


async def get_message_reactions(message_id: int, user_id: int) -> dict:
    """Счётчики по эмодзи для сообщения + своя реакция ({emoji: n, mine: ...})."""
    rows = await _fetchall(
        "SELECT emoji, COUNT(*) AS n FROM reactions WHERE message_id = ?"
        " GROUP BY emoji ORDER BY n DESC",
        (message_id,),
    )
    mine = await _fetchone(
        "SELECT emoji FROM reactions WHERE message_id = ? AND user_id = ?",
        (message_id, user_id),
    )
    out = {"counts": {r["emoji"]: r["n"] for r in rows}}
    if mine:
        out["mine"] = mine["emoji"]
    return out


async def get_reactions_map(user_id: int, character_id: int) -> dict:
    """Реакции всех сообщений диалога: {message_id: {'❤️': 2, ...}}."""
    rows = await _fetchall(
        "SELECT r.message_id AS mid, r.emoji AS emoji, COUNT(*) AS n"
        " FROM reactions r JOIN messages m ON m.id = r.message_id"
        " WHERE m.user_id = ? AND m.character_id = ?"
        " GROUP BY r.message_id, r.emoji",
        (user_id, character_id),
    )
    out = {}
    for r in rows:
        out.setdefault(r["mid"], {})[r["emoji"]] = r["n"]
    return out


# ------------------------------------------------------------------ 📌 заметки о сюжете

async def get_lore(user_id: int, character_id: int) -> str:
    row = await _fetchone(
        "SELECT text FROM lore_notes WHERE user_id = ? AND character_id = ?",
        (user_id, character_id),
    )
    return row["text"] if row else ""


async def set_lore(user_id: int, character_id: int, text: str) -> None:
    await _execute(
        "INSERT INTO lore_notes (user_id, character_id, text) VALUES (?, ?, ?)"
        " ON CONFLICT (user_id, character_id)"
        " DO UPDATE SET text = excluded.text, updated_at = datetime('now')",
        (user_id, character_id, text[:2000]),
    )


# ------------------------------------------------------------------ 🎁 ежедневный стрик

async def daily_checkin(user_id: int):
    """Отметка посещения раз в день: возвращает (streak, новый_ли_сегодня).
    Пропуск одного дня сбрасывает стрик на 1 (но не обнуляет совсем)."""
    from datetime import date, timedelta

    settings = await get_settings(user_id)
    today = date.today().isoformat()
    if settings["checkin_date"] == today:
        return settings["checkin_streak"], False
    streak = 1
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    if settings["checkin_date"] == yesterday:
        streak = settings["checkin_streak"] + 1
    await _execute(
        "UPDATE user_settings SET checkin_date = ?, checkin_streak = ?"
        " WHERE user_id = ?",
        (today, streak, user_id),
    )
    return streak, True


# ------------------------------------------------------------------ 📊 профиль пользователя

async def get_profile(user_id: int) -> dict:
    """Общая статистика: сообщения, герои, дни в игре, любимый герой."""
    total = await _fetchone(
        "SELECT COUNT(*) AS n FROM messages WHERE user_id = ?", (user_id,)
    )
    chars = await _fetchone(
        "SELECT COUNT(DISTINCT character_id) AS n FROM messages WHERE user_id = ?",
        (user_id,),
    )
    first = await _fetchone(
        "SELECT MIN(created_at) AS d FROM messages WHERE user_id = ?", (user_id,)
    )
    top = await _fetchone(
        "SELECT c.name AS name, c.cover AS cover, COUNT(*) AS n FROM messages m"
        " JOIN characters c ON c.id = m.character_id WHERE m.user_id = ?"
        " GROUP BY m.character_id ORDER BY n DESC LIMIT 1",
        (user_id,),
    )
    aff_sum = await _fetchone(
        "SELECT COALESCE(SUM(points), 0) AS p FROM affinity WHERE user_id = ?",
        (user_id,),
    )
    photos = await _fetchone(
        "SELECT COUNT(*) AS n FROM album WHERE user_id = ?", (user_id,)
    )
    saved = await _fetchone(
        "SELECT COUNT(*) AS n FROM favorites WHERE user_id = ?", (user_id,)
    )
    settings = await get_settings(user_id)
    # «Дней в игре»: полных дней с первого сообщения + 1 (сегодня включительно).
    days = 0
    if first and first["d"]:
        from datetime import date
        try:
            y, m, d = map(int, first["d"][:10].split("-"))
            days = (date.today() - date(y, m, d)).days + 1
        except (ValueError, TypeError):
            days = 1
    return {
        "messages": total["n"] if total else 0,
        "chars": chars["n"] if chars else 0,
        "days": days,
        "top_char": (
            {"name": top["name"], "cover": top["cover"], "n": top["n"]}
            if top else None
        ),
        "affinity_total": aff_sum["p"] if aff_sum else 0,
        "photos": photos["n"] if photos else 0,
        "saved": saved["n"] if saved else 0,
        "streak": settings["checkin_streak"],
    }
