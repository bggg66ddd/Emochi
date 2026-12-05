"""Telegram-часть проекта: команды и кнопка запуска Mini App.

Вся ролевая логика переехала в Mini App (webapp/ + server.py); бот теперь
тонкий: /start открывает приложение большой WebAppInfo-кнопкой, /help даёт
справку. Точка входа всего проекта — main.py (бот + веб-сервер в одном
процессе).
"""
import logging

from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command, CommandStart
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, Message, WebAppInfo

import config
import database as db
import seed_data

router = Router()
logger = logging.getLogger(__name__)

HELP_TEXT = """\
🎭 Глубокий текстовый ролеплей с героями фандомов — теперь как Mini App!

Что внутри:
• 10 готовых героев + конструктор собственных персонажей;
• обложки из реального арта — для своего героя выбираешь сам;
• литературные ответы на 3–5 абзацев (персонаж никогда не говорит за тебя);
• долгая память сюжета: окно 40 сообщений + сжатая сюжетная летопись;
• 📸 фото сцены, 🎙 озвучка прямой речи, 🔄 перегенерация;
• настройка своей персоны и смена модели OpenRouter.

Жми кнопку ниже — и вперёд, в историю!"""


def webapp_keyboard() -> InlineKeyboardMarkup:
    """Большая кнопка открытия Mini App."""
    return InlineKeyboardMarkup(inline_keyboard=[[
        InlineKeyboardButton(
            text="🎭 Открыть ролевой мир",
            web_app=WebAppInfo(url=config.WEBAPP_URL),
        )
    ]])


@router.message(CommandStart())
async def cmd_start(message: Message) -> None:
    await db.get_settings(message.from_user.id)
    name = message.from_user.first_name or "путник"
    if config.WEBAPP_CONFIGURED:
        await message.answer(
            f"✨ Привет, {name}!\n\n{HELP_TEXT}",
            reply_markup=webapp_keyboard(),
        )
    else:
        await message.answer(
            f"✨ Привет, {name}!\n\n{HELP_TEXT}\n\n"
            "⚠️ Кнопка приложения пока не активна: впиши свой адрес Mini App "
            "в файл TOKEN.txt (строка WEBAPP_URL=https://…onrender.com) и "
            "перезапусти сервер."
        )


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    if config.WEBAPP_CONFIGURED:
        await message.answer(HELP_TEXT, reply_markup=webapp_keyboard())
    else:
        await message.answer(HELP_TEXT)


async def seed_characters_if_empty() -> None:
    """Автозаполнение: если таблица characters пуста — создаются
    10 стартовых персонажей из seed_data.CHARACTERS."""
    if await db.characters_count() > 0:
        return
    for card in seed_data.CHARACTERS:
        await db.add_character(**card)
    logger.info("Посев базы: создано %d стартовых персонажей", len(seed_data.CHARACTERS))


def build_bot(token: str) -> tuple[Bot, Dispatcher]:
    """Собирает бота и диспетчер (вызывается из main.py)."""
    bot = Bot(token=token)
    dispatcher = Dispatcher()
    dispatcher.include_router(router)
    return bot, dispatcher
