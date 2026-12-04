"""Точка входа проекта: Telegram-бот + веб-сервер Mini App в одном процессе.

- aiohttp раздаёт webapp/ и API на порту PORT (из окружения; по умолчанию 8080);
- aiogram 3 работает long polling параллельно.

Запуск локально:  python main.py        (или start.bat на Windows)
Запуск на Render: Build: pip install -r requirements.txt
                  Start: python main.py (PORT задаёт платформа)
"""
import asyncio
import logging
import os
import sys

# Каталог проекта — в sys.path, чтобы запуск работал из любого CWD
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from aiohttp import web

import config
import database as db
import server
from bot import build_bot, seed_characters_if_empty

logger = logging.getLogger("main")


async def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    if not config.BOT_TOKEN or "сюда" in config.BOT_TOKEN:
        raise SystemExit(
            "❌ Не задан BOT_TOKEN. Открой TOKEN.txt и впиши токен от @BotFather."
        )
    if not config.OPENROUTER_API_KEY or "сюда" in config.OPENROUTER_API_KEY:
        logger.warning("OPENROUTER_API_KEY не заполнен — ответы персонажей будут падать!")
    if config.DEV_MODE:
        logger.warning("DEV_MODE=1: API открыт под демо-пользователем. "
                       "Только для локальной разработки!")

    await db.init_db()
    await seed_characters_if_empty()

    # --- Telegram-бот (long polling в фоновой задаче) ---
    tg_bot, dispatcher = build_bot(config.BOT_TOKEN)
    polling_task = asyncio.create_task(dispatcher.start_polling(tg_bot))

    # --- Веб-сервер Mini App ---
    app = server.create_app()
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=config.PORT)
    await site.start()

    logger.info("Mini App: http://localhost:%d  (DEV_MODE=%s)", config.PORT,
                config.DEV_MODE)
    logger.info("Модель по умолчанию: %s", config.LLM_MODEL)
    if not config.WEBAPP_CONFIGURED:
        logger.warning("WEBAPP_URL не настроен — кнопка Mini App в /start не "
                       "откроется. Впиши адрес в TOKEN.txt.")

    try:
        await asyncio.Event().wait()  # работаем до остановки процесса
    finally:
        polling_task.cancel()
        await runner.cleanup()
        await db.close_db()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("Сервер остановлен.")
        sys.exit(0)
