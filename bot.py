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
from telegram.error import NetworkError, TimedOut
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)
from telegram.request import HTTPXRequest

from app.checker import FREE, UsernameChecker
from app.config import (
    BATCH_SIZE,
    BOT_CONNECT_TIMEOUT,
    BOT_READ_TIMEOUT,
    BOT_WRITE_TIMEOUT,
    PROGRESS_EVERY,
    SEND_RETRIES,
    SEND_RETRY_DELAY,
    load_token,
)
from app.fragment import (
    MIN_BID,
    SALE_PRICE,
    fetch as fragment_fetch,
    summary as fragment_summary,
)
from app.generator import generate
from app.mtproto_check import (
    SESSION_PATH,
    FloodLimited,
    check_many as mtproto_check_many,
    make_client,
)

logging.basicConfig(
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    level=logging.INFO,
)
# httpx пишет полный адрес запроса, а в нём токен бота. Приглушаем.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("username-bot")

KEYBOARD = ReplyKeyboardMarkup(
    [["5 символов", "6 символов"], ["Стоп"]],
    resize_keyboard=True,
    one_time_keyboard=False,
)

# Клавиатура покоя: после остановки «Стоп» не нужен.
KEYBOARD_IDLE = ReplyKeyboardMarkup(
    [["5 символов", "6 символов"]],
    resize_keyboard=True,
    one_time_keyboard=False,
)

STOP_MARKUP = InlineKeyboardMarkup([[InlineKeyboardButton("Стоп", callback_data="stop")]])

WELCOME = (
    "Ищу свободные юзернеймы.\n"
    "Нажми кнопку с нужной длиной — бот будет проверять имена, пока не найдёт "
    "свободное, и пришлёт его сюда.\n"
    "Остановить поиск — кнопка «Стоп» внизу или слово «стоп».\n\n"
    "Свободное имя не может быть выставлено на продажу в Fragment: "
    "туда попадают только уже занятые имена."
)

PROGRESS_TEXT = "Проверено {checked} — занято {taken}, свободных {found}. Ищу дальше…"


def _fmt_price(value: float | None) -> str:
    """Цена для вывода: 6017.0 -> «6017»."""
    if value is None:
        return "—"
    return f"{value:,.0f}".replace(",", " ")


def _on_fragment(name: str) -> bool:
    """Есть ли точное имя на аукционе Fragment (признак занятого имени)."""
    try:
        records = fragment_fetch(name)
    except Exception:
        return False
    return any(record.name == name for record in records)


def _describe(name: str, info: dict | None) -> str:
    """Собрать текст про найденное имя: похожие на Fragment и цены."""
    lines = [f"Свободное: @{name}"]
    if not info or not info.get("records"):
        return lines[0]

    lines.append("Похожие на Fragment:")
    for record in info["records"][:6]:
        if record.kind == SALE_PRICE:
            lines.append(f"• @{record.name} — {_fmt_price(record.price)} TON (продан)")
        elif record.kind == MIN_BID:
            lines.append(f"• @{record.name} — {_fmt_price(record.price)} TON (сейчас)")
        else:
            lines.append(f"• @{record.name} — {_fmt_price(record.price)} TON")

    if info.get("avg_sold") is not None:
        lines.append(f"Средняя цена продаж: {_fmt_price(info['avg_sold'])} TON")
    elif info.get("avg_current") is not None:
        lines.append(f"Средняя цена сейчас: {_fmt_price(info['avg_current'])} TON")
    return "\n".join(lines)


# ---------- Общий клиент MTProto ----------
# Один файл сессии — два клиента конфликтуют («database is locked»),
# поэтому клиент создаётся один раз и переиспользуется всеми поисками.
_mtproto_client = None
_mtproto_lock = asyncio.Lock()


def _mtproto_ready() -> bool:
    """Настроен ли вход в MTProto (ключи есть и сессия сохранена)."""
    if not SESSION_PATH.with_suffix(".session").exists():
        return False
    try:
        from app.mtproto_check import _load_keys

        _load_keys()
        return True
    except Exception:
        return False


def _mtproto_blocked_for(context: ContextTypes.DEFAULT_TYPE) -> float:
    """Сколько секунд ещё нельзя проверять через MTProto (0 — можно)."""
    until = context.user_data.get("mtp_blocked_until", 0.0)
    return max(0.0, until - time.monotonic())


async def _get_mtproto(context: ContextTypes.DEFAULT_TYPE):
    """Вернуть общий запущенный клиент MTProto или None.

    None — если вход не настроен или Telegram придержал метод.
    """
    global _mtproto_client
    if not _mtproto_ready() or _mtproto_blocked_for(context) > 0:
        return None
    if _mtproto_client is not None and _mtproto_client.is_connected():
        return _mtproto_client
    async with _mtproto_lock:
        if _mtproto_client is None or not _mtproto_client.is_connected():
            # Создаём в основном цикле: Telethon при создании берёт
            # текущий event loop, а в отдельном потоке его нет.
            client = make_client()
            await client.start()
            _mtproto_client = client
    return _mtproto_client


async def _check_batch(usernames: list[str], mtproto_client) -> list[str]:
    """Проверить пачку: MTProto, если настроен, иначе t.me.

    :return: список свободных имён (без @).
    """
    if mtproto_client is not None:
        return await mtproto_check_many(mtproto_client, usernames)
    checker = UsernameChecker()
    return [name for name, _ in await asyncio.to_thread(checker.check_many, usernames)]


# ---------- Отправка сообщений ----------
async def _send(context: ContextTypes.DEFAULT_TYPE, chat_id: int, text: str, **kwargs) -> bool:
    """Отправить сообщение, повторив при таймауте сети.

    Одиночный сбой сети не должен ронять весь поиск: имя уже проверено,
    и терять его из-за одного таймаута жалко.

    :return: True, если сообщение ушло.
    """
    for attempt in range(1, SEND_RETRIES + 1):
        try:
            await context.bot.send_message(chat_id=chat_id, text=text, **kwargs)
            return True
        except (TimedOut, NetworkError) as exc:
            if attempt >= SEND_RETRIES:
                logger.warning(
                    "Сообщение не ушло после %d попыток: %s", attempt, exc
                )
                return False
            await asyncio.sleep(SEND_RETRY_DELAY * attempt)
    return False


async def _search(update: Update, context: ContextTypes.DEFAULT_TYPE, length: int) -> None:
    """Крутить поиск, пока пользователь не нажмёт «Стоп».

    Найденные свободные имена сразу присылаем в чат, поиск не прерываем.
    """
    message = update.message
    if message is None:
        return
    if context.user_data.get("busy"):
        await _send(context, message.chat_id, "Поиск уже идёт. Останови кнопкой «Стоп».")
        return

    context.user_data["busy"] = True
    context.user_data["stop"] = False
    context.user_data["seen"] = set()

    mtproto_client = await _get_mtproto(context)
    precise = mtproto_client is not None
    blocked_for = _mtproto_blocked_for(context)
    if blocked_for > 0:
        await _send(
            context,
            message.chat_id,
            "⚠ MTProto придержан, проверяю через t.me "
            f"(ещё {blocked_for / 3600:.1f} ч). Часть имён может быть призраками.",
        )

    # Сообщение с прогрессом. Если Telegram не ответил сразу — пробуем
    # ещё раз, иначе поиск оборвётся, не успев начаться.
    status_message = None
    for attempt in range(1, SEND_RETRIES + 1):
        try:
            status_message = await message.reply_text("Ищу…")
            break
        except (TimedOut, NetworkError) as exc:
            if attempt >= SEND_RETRIES:
                logger.warning("Не отправил сообщение о старте поиска: %s", exc)
            else:
                await asyncio.sleep(SEND_RETRY_DELAY * attempt)
    # Пытаемся закрепить сообщение с кнопкой «Стоп». В личном чате Telegram
    # это запрещено (pin работает только в группах и каналах) — не страшно.
    if status_message is not None:
        try:
            await context.bot.pin_chat_message(
                chat_id=message.chat_id,
                message_id=status_message.message_id,
                disable_notification=True,
            )
        except Exception:
            pass
    checked = 0
    found = 0
    found_names: list[str] = []
    last_progress = time.monotonic()

    try:
        while not context.user_data.get("stop"):
            names = generate(length, BATCH_SIZE)
            try:
                free = await _check_batch(names, mtproto_client)
            except FloodLimited as exc:
                # Придержка — не «занято». Запоминаем срок и дальше
                # проверяем через t.me, пока Telegram не отпустит.
                context.user_data["mtp_blocked_until"] = (
                    time.monotonic() + exc.seconds + 60
                )
                mtproto_client = None
                precise = False
                logger.warning("MTProto придержан на %d с", exc.seconds)
                await _send(
                    context,
                    message.chat_id,
                    "⚠ Telegram придержал точные проверки "
                    f"на {exc.seconds / 3600:.1f} ч. Дальше проверяю через t.me — "
                    "часть имён может оказаться призраками.",
                )
                free = await _check_batch(names, None)
            checked += len(names)

            fresh = [name for name in free if name not in context.user_data["seen"]]
            if fresh:
                context.user_data["seen"].update(fresh)
                for name in fresh:
                    # Занятые на Fragment в чат не попадают: там только
                    # зарегистрированные имена, даже если Bot API ошибся.
                    try:
                        if await asyncio.to_thread(_on_fragment, name):
                            continue
                        info = await asyncio.to_thread(fragment_summary, name)
                        text = _describe(name, info)
                    except Exception:
                        logger.exception("Не собрал данные по @%s", name)
                        info = None
                        text = _describe(name, None)
                    found += 1
                    found_names.append(name)
                    await _send(context, message.chat_id, text)

            if time.monotonic() - last_progress >= PROGRESS_EVERY:
                last_progress = time.monotonic()
                blocked = _mtproto_blocked_for(context)
                if precise:
                    mode = "MTProto"
                elif blocked > 0:
                    mode = f"t.me (MTProto придержан ещё {blocked / 3600:.1f} ч)"
                else:
                    mode = "t.me (возможны призраки)"
                try:
                    if status_message is not None:
                        await status_message.edit_text(
                            PROGRESS_TEXT.format(checked=checked, taken=checked - found, found=found)
                            + f"\nПроверка: {mode}"
                        )
                except Exception:
                    # Сообщение не изменилось или устарело — не страшно.
                    pass
    except Exception:
        logger.exception("Ошибка в поиске")
        await _send(context, message.chat_id, "Что-то пошло не так, поиск остановлен. Попробуй ещё раз.")
    finally:
        context.user_data["busy"] = False
        context.user_data["stop"] = False
        try:
            if status_message is not None:
                await status_message.edit_text(
                    f"⏹ Поиск остановлен. Проверено {checked}, свободных {found}."
                )
        except Exception:
            pass
        if found_names:
            text = "Найденные:\n" + "\n".join(f"@{name}" for name in found_names)
        else:
            text = "Ничего не нашёл."
        text += "\n\nВыбери длину для нового поиска."
        await _send(context, message.chat_id, text, reply_markup=KEYBOARD_IDLE)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Приветствие и клавиатура."""
    if update.message is None:
        return
    await update.message.reply_text(WELCOME, reply_markup=KEYBOARD)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Реакция на кнопки «5 символов» / «6 символов» и слово «стоп»."""
    text = (update.message.text or "").strip().lower() if update.message else ""
    if text in ("стоп", "stop", "останови", "хватит"):
        context.user_data["stop"] = True
        await update.message.reply_text("⏹ Останавливаю…")
        return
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
    status = await asyncio.to_thread(UsernameChecker().check, username)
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
        # Увеличенные таймауты: с дефолтными 5 секундами на подключение
        # отправка падала с ConnectTimeout при плохой сети.
        request = HTTPXRequest(
            connection_pool_size=8,
            connect_timeout=BOT_CONNECT_TIMEOUT,
            read_timeout=BOT_READ_TIMEOUT,
            write_timeout=BOT_WRITE_TIMEOUT,
        )
        application = (
            Application.builder()
            .token(load_token())
            .concurrent_updates(True)
            .request(request)
            .build()
        )
        application.add_handler(CommandHandler("start", start))
        application.add_handler(CommandHandler("check", check_one))
        application.add_handler(CallbackQueryHandler(stop_search, pattern="^stop$"))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
        application.add_error_handler(on_error)
        logger.info("Бот запущен")
        application.run_polling(allowed_updates=Update.ALL_TYPES)
    except KeyboardInterrupt:
        logger.info("Бот остановлен")
    finally:
        loop.close()


if __name__ == "__main__":
    main()