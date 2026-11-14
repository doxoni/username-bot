# -*- coding: utf-8 -*-
"""Телеграм-бот поиска свободных юзернеймов.

Запуск: python bot.py
Токен: переменная окружения TELEGRAM_TOKEN или файл token.txt в корне проекта.
"""

import asyncio
import logging

from telegram import ReplyKeyboardMarkup, Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.checker import FREE, UsernameChecker
from app.config import BATCH_SIZE, load_token
from app.generator import generate

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger("username-bot")

KEYBOARD = ReplyKeyboardMarkup(
    [["5 символов", "6 символов"]],
    resize_keyboard=True,
    one_time_keyboard=False,
)

WELCOME = (
    "Ищу свободные юзернеймы.\n"
    "Нажми кнопку с нужной длиной — бот сгенерирует читабельные имена "
    "из букв и проверит, свободны ли они.\n\n"
    "Свободное имя не может быть выставлено на продажу в Fragment: "
    "туда попадают только уже занятые имена."
)

BUSY_TEXT = "Идёт поиск, подожди немного…"
NO_FREE_TEXT = "Свободных имён не нашлось. Попробуй ещё раз."


async def _search(update: Update, context: ContextTypes.DEFAULT_TYPE, length: int) -> None:
    """Сгенерировать и проверить пачку имён, отправить свободные в чат."""
    message = update.message
    if message is None:
        return
    if context.user_data.get("busy"):
        await message.reply_text(BUSY_TEXT)
        return

    context.user_data["busy"] = True
    try:
        names = generate(length, BATCH_SIZE)
        checker = UsernameChecker(load_token())
        await message.reply_text(f"Проверяю {len(names)} имён…")
        free = await asyncio.to_thread(checker.check_many, names)
    finally:
        context.user_data["busy"] = False

    if not free:
        await message.reply_text(NO_FREE_TEXT)
        return

    lines = "\n".join(f"@{name}" for name, _ in free)
    await message.reply_text(f"Свободные ({len(free)}):\n{lines}")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Приветствие и клавиатура."""
    if update.message is None:
        return
    await update.message.reply_text(WELCOME, reply_markup=KEYBOARD)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Реакция на кнопки и на текст «5» / «6»."""
    text = (update.message.text or "").strip().lower() if update.message else ""
    if text in ("5 символов", "5", "5 symbols", "5 символа"):
        await _search(update, context, 5)
    elif text in ("6 символов", "6", "6 symbols", "6 символов"):
        await _search(update, context, 6)
    else:
        await update.message.reply_text(
            "Нажми кнопку «5 символов» или «6 символов».", reply_markup=KEYBOARD
        )


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Логируем ошибки, чтобы бот не падал."""
    logger.error("Ошибка при обработке обновления: %s", context.error)


def main() -> None:
    """Запустить бота в режиме long polling."""
    # Python 3.14: get_event_loop() больше не создаёт loop сам,
    # поэтому создаём и ставим его явно до запуска бота.
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        application = Application.builder().token(load_token()).build()
        application.add_handler(CommandHandler("start", start))
        application.add_handler(MessageHandler(filters.Regex(r"^(5|6)(\s*символ.*)?$"), on_text))
        application.add_error_handler(on_error)
        logger.info("Бот запущен")
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        loop.close()


if __name__ == "__main__":
    main()