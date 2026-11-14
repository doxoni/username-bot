# -*- coding: utf-8 -*-
"""Телеграм-бот поиска свободных юзернеймов.

Запуск: python bot.py
Токен: переменная окружения TELEGRAM_TOKEN или файл token.txt в корне проекта.

Бот ищет имя до тех пор, пока не найдёт свободное, и присылает его в чат.
Поиск можно остановить кнопкой «Стоп».
"""

import asyncio
import logging
import time

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from app.checker import FREE, UsernameChecker
from app.config import (
    BATCH_SIZE,
    MAX_CHECKS,
    PROGRESS_EVERY,
    load_token,
)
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

STOP_MARKUP = InlineKeyboardMarkup([[InlineKeyboardButton("Стоп", callback_data="stop")]])

WELCOME = (
    "Ищу свободные юзернеймы.\n"
    "Нажми кнопку с нужной длиной — бот будет проверять имена, пока не найдёт "
    "свободное, и пришлёт его сюда.\n\n"
    "Свободное имя не может быть выставлено на продажу в Fragment: "
    "туда попадают только уже занятые имена."
)

PROGRESS_TEXT = "Проверено {checked} имён — пока всё занято, ищу дальше…"
NOT_FOUND_TEXT = (
    "Проверил {checked} имён — свободных не нашлось.\n"
    "Попробуй «6 символов»: там вариантов больше."
)


async def _search(update: Update, context: ContextTypes.DEFAULT_TYPE, length: int) -> None:
    """Искать свободное имя, пока не найдём, и отправить его в чат."""
    message = update.message
    if message is None:
        return
    if context.user_data.get("busy"):
        await message.reply_text("Идёт поиск, подожди или нажми «Стоп».")
        return

    context.user_data["busy"] = True
    context.user_data["stop"] = False
    checker = UsernameChecker(load_token())
    status_message = await message.reply_text("Ищу свободное имя…", reply_markup=STOP_MARKUP)
    checked = 0
    last_progress = time.monotonic()

    try:
        while checked < MAX_CHECKS:
            if context.user_data.get("stop"):
                await status_message.edit_text("Остановлено.")
                return

            names = generate(length, BATCH_SIZE)
            free = await asyncio.to_thread(checker.check_many, names)
            checked += len(names)

            if free:
                # Перепроверяем найденное, чтобы не присылать занятые.
                free = await asyncio.to_thread(
                    checker.check_many, [name for name, _ in free]
                )
                if free:
                    lines = "\n".join(f"@{name}" for name, _ in free)
                    await status_message.edit_text(f"Свободные ({len(free)}):\n{lines}")
                    return

            if time.monotonic() - last_progress >= PROGRESS_EVERY:
                last_progress = time.monotonic()
                try:
                    await status_message.edit_text(
                        PROGRESS_TEXT.format(checked=checked), reply_markup=STOP_MARKUP
                    )
                except Exception:
                    # Сообщение не изменилось или устарело — не страшно.
                    pass

        await status_message.edit_text(NOT_FOUND_TEXT.format(checked=checked))
    finally:
        context.user_data["busy"] = False
        context.user_data["stop"] = False


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Приветствие и клавиатура."""
    if update.message is None:
        return
    await update.message.reply_text(WELCOME, reply_markup=KEYBOARD)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Реакция на кнопки «5 символов» / «6 символов»."""
    text = (update.message.text or "").strip().lower() if update.message else ""
    if text in ("5 символов", "5", "5 symbols"):
        await _search(update, context, 5)
    elif text in ("6 символов", "6", "6 symbols"):
        await _search(update, context, 6)
    else:
        await update.message.reply_text(
            "Нажми кнопку «5 символов» или «6 символов».", reply_markup=KEYBOARD
        )


async def stop_search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Кнопка «Стоп» под сообщением поиска."""
    query = update.callback_query
    if query is None:
        return
    await query.answer("Останавливаю…")
    context.user_data["stop"] = True


async def check_one(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Диагностика: /check <username> — показать ответ Telegram."""
    if update.message is None:
        return
    if not context.args:
        await update.message.reply_text("Использование: /check <username>")
        return
    username = context.args[0].lstrip("@")
    status = await asyncio.to_thread(UsernameChecker(load_token()).check, username)
    await update.message.reply_text(f"@{username}: {status}")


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
        application.add_handler(CommandHandler("check", check_one))
        application.add_handler(CallbackQueryHandler(stop_search, pattern="^stop$"))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
        application.add_error_handler(on_error)
        logger.info("Бот запущен")
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    finally:
        loop.close()


if __name__ == "__main__":
    main()