# -*- coding: utf-8 -*-
"""Телеграм-бот поиска свободных юзернеймов.

Запуск: python bot.py
Токен: переменная окружения TELEGRAM_TOKEN или файл token.txt в корне проекта.

Как работает:
  1. Пользователь нажимает «5 символов» или «6 символов»;
  2. пишет, сколько свободных имён найти (в пределах своей квоты);
  3. бот проверяет имена и присылает найденные по мере поступления.

Проверка идёт через аккаунты из папки sessions/ (Telethon,
account.checkUsername): так в результат не попадают «призраки» — имена, которые
Telegram зарезервировал после удаления аккаунта. Имена проверяются по одному,
аккаунты идут по кругу — так Telegram не считает проверку спамом. Если аккаунтов
нет или все придержаны — бот проверяет через страницу t.me: быстрее, но часть
имён может оказаться призраками.

Квота: админ выдаёт её командой /ad <user_id> <количество>. Без квоты поиск
не запускается.
"""

import asyncio
import logging
import os
import shutil
import tempfile
import threading
import time
from pathlib import Path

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

from app.checker import UsernameChecker
from app.config import (
    BOT_CONNECT_TIMEOUT,
    BOT_READ_TIMEOUT,
    BOT_WRITE_TIMEOUT,
    MAX_CHECKS,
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
from app import quota, store
from app.health import start as start_health
from app.generator import generate
from app.mtproto_check import FloodLimited
from app.pool import AccountPool
from app.tdata import (
    is_tdata_archive,
    looks_like_tdata,
    to_session,
    unpack_tdata,
)
from app.sessions import (
    SESSION_DIR,
    account_from_file,
    find_session_for_json,
    json_file_name,
    save_session,
    session_file_name,
)
from app import quota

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
    "Ищу свободные юзернеймы.\n\n"
    "1. Нажми «5 символов» или «6 символов».\n"
    "2. Напиши, сколько свободных имён найти.\n"
    "3. Бот проверит имена через Telegram и пришлёт найденные.\n\n"
    "Остановить поиск — кнопка «Стоп» внизу или слово «стоп».\n\n"
    "Добавить аккаунт для проверки (только админ), три способа на выбор:\n"
    "• файлом .session + .json в чат;\n"
    "• архивом tdata (Telegram Desktop);\n"
    "• командой /add — по номеру телефона (телефон → код → пароль 2FA).\n\n"
    "Сначала админ должен выдать квоту: /ad <твой id> <сколько>.\n"
    "Свободное имя не может быть выставлено на продажу в Fragment: "
    "туда попадают только уже занятые имена."
)

PROGRESS_TEXT = (
    "Проверено {checked} — занято {taken}, свободных {found} из {target}.\n"
    "Проверка: {mode}"
)

NO_QUOTA_TEXT = (
    "Квота не выдана — поиск не начнётся.\n"
    "Попроси админа: /ad {user_id} <сколько>\n"
    "Твой id: {user_id}"
)

# Сколько байт принимаем в файле сессии: .session — это SQLite на десятки КБ,
# всё, что заведомо больше, валидной сессией быть не может.
MAX_SESSION_BYTES = 5 * 1024 * 1024

# Telegram не отдаёт боту файлы больше 20 МБ — архив tdata крупнее не скачать.
MAX_TDATA_BYTES = 20 * 1024 * 1024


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


# ---------- Проверка ----------
def _pool(context: ContextTypes.DEFAULT_TYPE) -> AccountPool | None:
    """Пул аккаунтов из состояния приложения (None — проверяем через t.me)."""
    pool = context.bot_data.get("pool")
    return pool if isinstance(pool, AccountPool) else None


async def _check_via_t_me(usernames: list[str]) -> list[str]:
    """Проверить пачку через страницу t.me (запасной путь)."""
    checker = UsernameChecker()
    return [name for name, _ in await asyncio.to_thread(checker.check_many, usernames)]


async def _check_one(name: str, pool: AccountPool | None, tme_until: float) -> bool:
    """Проверить одно имя: аккаунтом, если он на связи, иначе через t.me.

    :param tme_until: до этого момента (time.monotonic) аккаунты не трогаем.
    """
    if pool is not None and pool.is_alive() and time.monotonic() >= tme_until:
        return await pool.check_one(name)
    return name in await _check_via_t_me([name])


async def _offer_name(
    context: ContextTypes.DEFAULT_TYPE,
    chat_id: int,
    user_id: int,
    name: str,
    already_found: set[str],
    notify_admins: bool,
) -> bool:
    """Отправить одно свободное имя: Filter, цена, отправка, списание квоты.

    :return: True, если имя ушло пользователю.
    """
    if name in already_found:
        return False
    # Занятые на Fragment в чат не попадают: там только
    # зарегистрированные имена, даже если Bot API ошибся.
    try:
        if await asyncio.to_thread(_on_fragment, name):
            return False
        info = await asyncio.to_thread(fragment_summary, name)
        text = _describe(name, info)
    except Exception:
        logger.exception("Не собрал данные по @%s", name)
        info = None
        text = _describe(name, None)

    if not await _send(context, chat_id, text):
        return False

    quota.take(user_id)
    quota.remember(name, user_id)
    already_found.add(name)
    if notify_admins:
        await _notify_admins(context, name, info, user_id)
    return True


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


async def _notify_admins(
    context: ContextTypes.DEFAULT_TYPE,
    name: str,
    info: dict | None,
    requester_id: int,
) -> None:
    """Сообщить админам, что нашёлся свободный 5-символьный юзернейм.

    Кому: всем из admins.txt, кроме того, кто ищет — ему имя уже ушло.
    Если админ не начинал чат с ботом, Telegram не пустит: просто пропускаем.
    """
    lines = [f"🟢 Свободен 5-символьный: @{name}"]
    if info and info.get("avg_sold") is not None:
        lines.append(f"Средняя цена продаж: {_fmt_price(info['avg_sold'])} TON")
    elif info and info.get("avg_current") is not None:
        lines.append(f"Средняя цена сейчас: {_fmt_price(info['avg_current'])} TON")
    text = "\n".join(lines)

    for admin_id in quota.read_admin_ids():
        if admin_id == requester_id:
            continue
        try:
            await context.bot.send_message(chat_id=admin_id, text=text)
        except Exception as exc:
            logger.warning("Не уведомил админа %s: %s", admin_id, type(exc).__name__)


async def _ask_count(update: Update, context: ContextTypes.DEFAULT_TYPE, length: int) -> None:
    """Спросить, сколько свободных имён найти."""
    message = update.message
    if message is None:
        return

    user_id = update.effective_user.id if update.effective_user else message.chat_id
    limit = quota.remaining(user_id)
    if limit <= 0:
        await _send(context, message.chat_id, NO_QUOTA_TEXT.format(user_id=user_id))
        return

    context.user_data["ask_length"] = length
    await message.reply_text(
        f"Длина {length} символов. Сколько свободных имён найти?\n"
        f"По квоте доступно: {limit}.\n"
        "Напиши число."
    )


async def _search(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    length: int,
    count: int,
) -> None:
    """Крутить поиск, пока не наберём count свободных имён или не нажмут «Стоп».

    Найденные свободные имена сразу присылаем в чат, поиск не прерываем.
    """
    message = update.message
    if message is None:
        return
    if context.user_data.get("busy"):
        await _send(context, message.chat_id, "Поиск уже идёт. Останови кнопкой «Стоп».")
        return

    user_id = update.effective_user.id if update.effective_user else message.chat_id
    limit = quota.remaining(user_id)
    if limit <= 0:
        await _send(context, message.chat_id, NO_QUOTA_TEXT.format(user_id=user_id))
        return
    if count > limit:
        await _send(
            context,
            message.chat_id,
            f"Запросил {count}, по квоте доступно {limit}. Ищу {limit}.",
        )
        count = limit
    if count <= 0:
        return

    context.user_data["busy"] = True
    context.user_data["stop"] = False
    context.user_data["seen"] = set()

    # Имена, которые бот уже кому-то выдавал: повторно не предлагаем.
    already_found = quota.found_names()

    pool = _pool(context)
    tme_until = 0.0
    warned_tme = False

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
    quota_left = True
    # Все имена, которые уже проверяли: генерируем только новые.
    checked_names: set[str] = set()

    try:
        while not context.user_data.get("stop") and found < count and checked < MAX_CHECKS:
            # Проверяем строго по одному имени: так Telegram не считает это
            # спамом. Аккаунты идут по кругу, у каждого своя пауза.
            names = generate(length, 1, exclude=checked_names)
            if not names:
                break
            name = names[0]
            checked_names.add(name)

            try:
                free = await _check_one(name, pool, tme_until)
            except FloodLimited as exc:
                # Все аккаунты придержаны — дальше проверяем через t.me.
                tme_until = time.monotonic() + exc.seconds + 60
                logger.warning("Все аккаунты придержаны на %d с", exc.seconds)
                if not warned_tme:
                    warned_tme = True
                    await _send(
                        context,
                        message.chat_id,
                        "⚠ Все аккаунты придержаны Telegram. Дальше проверяю через "
                        "t.me — часть имён может оказаться призраками.",
                    )
                free = name in await _check_via_t_me([name])
            except Exception:
                logger.exception("Не проверил имя через аккаунты")
                await _send(
                    context, message.chat_id, "Что-то пошло не так, поиск остановлен. Попробуй ещё раз."
                )
                return
            checked += 1

            if free:
                if await _offer_name(
                    context,
                    message.chat_id,
                    user_id,
                    name,
                    already_found,
                    notify_admins=(length == 5),
                ):
                    found += 1
                    found_names.append(name)
            if quota.remaining(user_id) <= 0:
                quota_left = False
            if time.monotonic() - last_progress >= PROGRESS_EVERY:
                last_progress = time.monotonic()
                mode = _mode_text(pool, tme_until)
                try:
                    if status_message is not None:
                        await status_message.edit_text(
                            PROGRESS_TEXT.format(
                                checked=checked,
                                taken=checked - found,
                                found=found,
                                target=count,
                            )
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
        context.user_data.pop("ask_length", None)
        try:
            if status_message is not None:
                await status_message.edit_text(
                    f"⏹ Поиск остановлен. Проверено {checked}, свободных {found} из {count}."
                )
        except Exception:
            pass
        if found_names:
            text = "Найденные:\n" + "\n".join(f"@{name}" for name in found_names)
        else:
            text = "Ничего не нашёл."
        if not quota_left:
            text += "\n\nКвота кончилась. Попроси админа: /ad " + str(user_id) + " <сколько>"
        else:
            text += "\n\nВыбери длину для нового поиска."
        await _send(context, message.chat_id, text, reply_markup=KEYBOARD_IDLE)


def _mode_text(pool: AccountPool | None, tme_until: float) -> str:
    """Как сейчас идёт проверка: аккаунты или t.me."""
    if pool is not None and pool.is_alive() and time.monotonic() >= tme_until:
        return f"аккаунты ({pool.alive_count})"
    wait = max(0, tme_until - time.monotonic())
    if wait > 0:
        return f"t.me (аккаунты придержаны ещё {wait / 3600:.1f} ч)"
    if pool is not None and pool.alive_count == 0:
        return "t.me (аккаунтов нет)"
    return "t.me"


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Приветствие и клавиатура. Заодно показывает id — его нужно назвать админу."""
    if update.message is None:
        return
    user_id = update.effective_user.id if update.effective_user else 0
    await update.message.reply_text(WELCOME + f"\nТвой id: {user_id}", reply_markup=KEYBOARD)


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Реакция на кнопки длины, ввод числа, «стоп» и шаги /add."""
    if update.message is None:
        return
    raw = (update.message.text or "").strip()
    text = raw.lower()
    if text in ("стоп", "stop", "останови", "хватит"):
        context.user_data["stop"] = True
        await _cancel_add_account(context)
        await update.message.reply_text("⏹ Останавливаю…")
        return

    # Шаги добавления аккаунта по номеру важнее кнопок.
    if await _handle_add_step(update, context, raw):
        return

    ask_length = context.user_data.get("ask_length")
    if ask_length is not None:
        if not text.isdigit():
            await update.message.reply_text(
                "Напиши число — сколько свободных имён найти.", reply_markup=KEYBOARD
            )
            return
        context.user_data.pop("ask_length", None)
        await _search(update, context, ask_length, int(text))
        return

    if text in ("5 символов", "5", "5 symbols"):
        await _ask_count(update, context, 5)
    elif text in ("6 символов", "6", "6 symbols"):
        await _ask_count(update, context, 6)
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


async def status(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/status — сколько аккаунтов на связи (без личных данных)."""
    if update.message is None:
        return
    pool = _pool(context)
    if pool is None:
        await update.message.reply_text("Проверка: t.me (аккаунтов нет).")
        return
    wait = pool.blocked_seconds()
    line = f"Аккаунтов на связи: {pool.alive_count} из {len(pool.accounts)}."
    if wait > 0 and pool.alive_count > 0:
        line += f" Придержаны ещё {wait / 3600:.1f} ч."
    await update.message.reply_text(line)


async def admin_quota(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/ad <user_id> <сколько> — выдать квоту, /ad list — список."""
    if update.message is None:
        return
    user_id = update.effective_user.id if update.effective_user else 0
    if not quota.is_admin(user_id):
        return

    args = context.args or []
    if not args:
        await update.message.reply_text(
            "Использование:\n"
            "/ad <user_id> <сколько> — выдать квоту\n"
            "/ad add <user_id> <сколько> — увеличить\n"
            "/ad list — список\n"
            "/ad mine <user_id> — убрать админа\n"
            "/ad set <user_id> — сделать админом"
        )
        return

    if args[0] == "list":
        rows = quota.list_all()
        if not rows:
            await update.message.reply_text("Квоты пока никому не выданы.")
            return
        lines = ["Квоты:"]
        for row_user_id, limit, used in rows:
            lines.append(f"• {row_user_id}: {used} из {limit} (осталось {max(0, limit - used)})")
        await update.message.reply_text("\n".join(lines))
        return

    if args[0] in ("set", "mine"):
        if len(args) < 2 or not args[1].isdigit():
            await update.message.reply_text("Использование: /ad set <user_id>")
            return
        changed = quota.set_admin(int(args[1]), admin=args[0] == "set")
        await update.message.reply_text(
            f"Готово: {args[1]} — админ." if args[0] == "set" else f"Готово: {args[1]} — не админ."
            if changed else "Список админов не изменился."
        )
        return

    if len(args) != 2 or not args[0].lstrip("-").isdigit() or not args[1].isdigit():
        await update.message.reply_text(
            "Использование: /ad <user_id> <сколько>\n/ad list — список"
        )
        return

    target = int(args[0])
    count = int(args[1])
    if count <= 0:
        await update.message.reply_text("Количество должно быть больше нуля.")
        return
    quota.set_limit(target, count)
    await update.message.reply_text(f"Квота {target}: {count} имён.")


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Логируем ошибки, чтобы бот не падал."""
    logger.error("Ошибка при обработке обновления: %s", context.error)


# ---------- Приём сессии файлом ----------
# Сколько ждём остальные файлы альбома (медиа-группы), секунды.
MEDIA_GROUP_WAIT = 1.5


async def _save_document(document, target: Path) -> bool:
    """Скачать документ Telegram в файл.

    :return: True, если файл сохранён.
    """
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        await document.get_file().download_to_drive(str(target))
        return True
    except Exception:
        logger.exception("Не скачал файл %s", target.name)
        return False


async def _is_sqlite(path: Path) -> bool:
    """Файл похож на сессию Telethon (SQLite)."""
    try:
        with path.open("rb") as stream:
            return stream.read(16).startswith(b"SQLite format 3")
    except OSError:
        return False


async def _connect_session_file(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, target: Path
) -> None:
    """Подключить аккаунт по файлу сессии: облако, пул, ответ в чат."""
    # Сразу отдаём файл в облако: локальная папка живёт только до пересборки.
    if await asyncio.to_thread(store.backup_session, target):
        logger.info("Сессия сохранена в облако")

    account = account_from_file(target)
    if account is None:
        await _send(
            context,
            chat_id,
            "Не нашёл ключей MTProto. Положи mtproto_keys.txt или задай "
            "TELETHON_API_ID и TELETHON_API_HASH.",
        )
        return

    pool = _pool(context)
    if pool is None:
        await _send(context, chat_id, "Пул аккаунтов не запущен. Перезапусти бота.")
        return

    ok = await pool.add_account(account)
    if ok:
        await _send(context, chat_id, f"✅ Аккаунт добавлен. На связи: {pool.alive_count}.")
    else:
        await _send(
            context,
            chat_id,
            "Файл сохранён, но аккаунт не авторизован — сессия отозвана или "
            "не подошла. Попробуй другую сессию.",
        )


async def _handle_session(context: ContextTypes.DEFAULT_TYPE, message) -> None:
    """Принять файл .session, проверить и подключить аккаунт."""
    document = message.document
    file_name = document.file_name or "session.session"
    if document.file_size and document.file_size > MAX_SESSION_BYTES:
        await message.reply_text("Файл слишком большой для сессии Telegram.")
        return

    await _send(context, message.chat_id, "Получил файл, подключаю…")

    target = SESSION_DIR / session_file_name(file_name)
    if not await _save_document(document, target):
        await _send(context, message.chat_id, "Не смог скачать файл. Попробуй ещё раз.")
        return

    # Проверяем, что это действительно сессия Telethon (файл SQLite).
    if not await asyncio.to_thread(_is_sqlite, target):
        target.unlink(missing_ok=True)
        await _send(
            context,
            message.chat_id,
            "Это не файл сессии Telegram (.session). Пришли именно .session.",
        )
        return

    await _connect_session_file(context, message.chat_id, target)


async def _handle_keys(context: ContextTypes.DEFAULT_TYPE, message) -> None:
    """Принять файл .json с ключами и подключить сессию, если она уже есть."""
    document = message.document
    file_name = document.file_name or "keys.json"
    if document.file_size and document.file_size > MAX_SESSION_BYTES:
        await message.reply_text("Файл слишком большой для ключей.")
        return

    target = SESSION_DIR / json_file_name(file_name)
    if not await _save_document(document, target):
        await _send(context, message.chat_id, "Не смог скачать ключи. Попробуй ещё раз.")
        return

    # Ключи тоже живут в облаке: иначе пропадут при пересборке контейнера.
    await asyncio.to_thread(store.backup_session, target)

    session = find_session_for_json(target)
    if session is None:
        await _send(
            context, message.chat_id, "Ключи сохранены. Пришли .session с таким же именем."
        )
        return

    await _send(context, message.chat_id, "Ключи получил, подключаю сессию…")
    await _connect_session_file(context, message.chat_id, session)


async def _handle_document(context: ContextTypes.DEFAULT_TYPE, message) -> None:
    """Разобрать один присланный файл: ключи, сессия, tdata или чужое."""
    file_name = (message.document.file_name or "").lower()
    if file_name.endswith(".json"):
        await _handle_keys(context, message)
        return
    if file_name.endswith(".session"):
        await _handle_session(context, message)
        return
    if file_name.endswith(".zip"):
        await _handle_tdata_archive(context, message)
        return
    await _send(
        context,
        message.chat_id,
        "Пришли .session, .json с ключами или архив с tdata.",
    )


async def _handle_documents(context: ContextTypes.DEFAULT_TYPE, messages: list) -> None:
    """Разобрать альбом: ключи первыми, файлы tdata — пачкой в папку."""
    if any(looks_like_tdata(m.document.file_name or "") for m in messages):
        await _handle_tdata_files(context, messages)
        return
    ordered = sorted(
        messages,
        key=lambda m: 0 if (m.document.file_name or "").lower().endswith(".json") else 1,
    )
    for message in ordered:
        await _handle_document(context, message)


async def _handle_tdata_archive(context: ContextTypes.DEFAULT_TYPE, message) -> None:
    """Принять архив с tdata, распаковать и собрать сессию."""
    document = message.document
    chat_id = message.chat_id
    if document.file_size and document.file_size > MAX_TDATA_BYTES:
        await message.reply_text(
            "Архив больше 20 МБ — Telegram не отдаст его боту. "
            "Пришли .session или файлы tdata по отдельности."
        )
        return

    await _send(context, chat_id, "Распаковываю tdata…")
    workdir = Path(tempfile.mkdtemp(prefix="tdata_"))
    archive = workdir / "tdata.zip"
    try:
        if not await _save_document(document, archive):
            await _send(context, chat_id, "Не смог скачать архив. Попробуй ещё раз.")
            return
        if not await asyncio.to_thread(is_tdata_archive, archive):
            await _send(
                context,
                chat_id,
                "В архиве нет файлов tdata. Пришли архив с папкой tdata.",
            )
            return
        tdata_dir = await asyncio.to_thread(unpack_tdata, archive, workdir / "unpacked")
        if tdata_dir is None:
            await _send(
                context,
                chat_id,
                "Внутри нет папки tdata. Пришли архив с папкой tdata.",
            )
            return
        session_stem = SESSION_DIR / f"tdata_{int(time.time())}"
        ok = await to_session(tdata_dir, session_stem)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    if not ok:
        await _send(
            context, chat_id, "Не смог собрать сессию из tdata. Попробуй прислать .session."
        )
        return
    await _connect_session_file(context, chat_id, session_stem.with_suffix(".session"))


async def _handle_tdata_files(context: ContextTypes.DEFAULT_TYPE, messages: list) -> None:
    """Собрать сессию из файлов tdata, присланных альбомом."""
    chat_id = messages[0].chat_id
    await _send(context, chat_id, "Собираю сессию из файлов tdata…")

    workdir = Path(tempfile.mkdtemp(prefix="tdata_"))
    tdata_dir = workdir / "tdata"
    tdata_dir.mkdir(parents=True, exist_ok=True)
    try:
        for message in messages:
            name = Path(message.document.file_name or "file").name
            await _save_document(message.document, tdata_dir / name)
        session_stem = SESSION_DIR / f"tdata_{int(time.time())}"
        ok = await to_session(tdata_dir, session_stem)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)

    if not ok:
        await _send(
            context,
            chat_id,
            "Не смог собрать сессию из файлов tdata. Лучше пришли архив с папкой tdata.",
        )
        return
    await _connect_session_file(context, chat_id, session_stem.with_suffix(".session"))


async def _flush_media_group(
    context: ContextTypes.DEFAULT_TYPE, media_group_id: int
) -> None:
    """Обработать альбом целиком, когда все файлы дошли."""
    await asyncio.sleep(MEDIA_GROUP_WAIT)
    groups = context.bot_data.get("media_groups", {})
    pending = groups.pop(media_group_id, None)
    if not pending:
        return
    await _handle_documents(context, pending["messages"])


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Принять файлы аккаунта из чата и подключить его на лету.

    Файлы сессии — полный доступ к аккаунту, поэтому принимаем их только
    от админов. Бот понимает три способа (на выбор, как удобнее):
      • .session + .json — сессия и ключи (можно альбомом);
      • tdata — архив с папкой Telegram Desktop (opentele достаёт сессию);
      • вход по номеру телефона — команда /add.

    Ключи api_id/api_hash берутся из json рядом с сессией, затем из
    mtproto_keys.txt или переменных окружения.
    """
    message = update.message
    if message is None or message.document is None:
        return
    user_id = update.effective_user.id if update.effective_user else 0
    if not quota.is_admin(user_id):
        await message.reply_text("Присылать сессии могут только админы.")
        return

    media_group_id = message.media_group_id
    if media_group_id is not None:
        # Файлы альбома приходят отдельными сообщениями — соберём их вместе.
        groups = context.bot_data.setdefault("media_groups", {})
        pending = groups.setdefault(media_group_id, {"messages": [], "task": None})
        pending["messages"].append(message)
        if pending["task"] is None:
            pending["task"] = asyncio.create_task(
                _flush_media_group(context, media_group_id)
            )
        return

    await _handle_document(context, message)


# ---------- Добавление аккаунта по номеру ----------
async def add_account(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/add — добавить аккаунт по номеру телефона (телефон → код → 2FA)."""
    message = update.message
    if message is None:
        return
    user_id = update.effective_user.id if update.effective_user else 0
    if not quota.is_admin(user_id):
        await message.reply_text("Добавлять аккаунты могут только админы.")
        return
    await _cancel_add_account(context)
    context.user_data["add_step"] = "phone"
    await message.reply_text(
        "Пришли номер телефона в формате +380XXXXXXXXX.\n"
        "Я запрошу код из Telegram, потом спрошу пароль 2FA, если он включён.\n"
        "Отменить — «стоп»."
    )


async def _cancel_add_account(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Забыть начатый ввод аккаунта и отключить клиент."""
    client = context.user_data.pop("add_client", None)
    context.user_data.pop("add_phone", None)
    context.user_data.pop("add_step", None)
    if client is not None:
        try:
            await client.disconnect()
        except Exception:
            pass


async def _begin_login(phone: str):
    """Создать клиент и запросить код.

    :return: (клиент, уже_авторизован).
    """
    from telethon import TelegramClient

    from app.mtproto_check import _load_keys

    api_id, api_hash = _load_keys()
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(str(SESSION_DIR / phone.lstrip("+")), api_id, api_hash)
    await client.connect()
    if await client.is_user_authorized():
        return client, True
    await client.send_code_request(phone)
    return client, False


async def _finish_add_account(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, client, phone: str
) -> None:
    """Сохранить сессию, отключить клиент и подключить аккаунт в пул."""
    try:
        await client.session.save()
    except Exception:
        logger.warning("Не сохранил сессию", exc_info=True)
    target = SESSION_DIR / f"{phone.lstrip('+')}.session"
    await _cancel_add_account(context)
    await _connect_session_file(context, chat_id, target)


async def _handle_add_step(
    update: Update, context: ContextTypes.DEFAULT_TYPE, text: str
) -> bool:
    """Сделать шаг ввода аккаунта по номеру. True — текст был по делу."""
    step = context.user_data.get("add_step")
    if step is None:
        return False

    message = update.message
    chat_id = message.chat_id
    user_id = update.effective_user.id if update.effective_user else 0
    if not quota.is_admin(user_id):
        await _cancel_add_account(context)
        await _send(context, chat_id, "Добавлять аккаунты могут только админы.")
        return True

    if step == "phone":
        phone = text.strip()
        if not phone.startswith("+"):
            phone = "+" + phone
        if not phone[1:].isdigit() or len(phone[1:]) < 7:
            await _send(context, chat_id, "Не похоже на номер. Формат: +380XXXXXXXXX.")
            return True
        await _send(context, chat_id, "Запрашиваю код…")
        try:
            client, authorized = await _begin_login(phone)
        except Exception as exc:
            await _cancel_add_account(context)
            logger.warning("Не начал вход: %s", type(exc).__name__)
            await _send(context, chat_id, "Не отправил код. Попробуй ещё раз: /add")
            return True

        context.user_data["add_client"] = client
        context.user_data["add_phone"] = phone
        if authorized:
            await _finish_add_account(context, chat_id, client, phone)
        else:
            context.user_data["add_step"] = "code"
            await _send(context, chat_id, "Код отправлен. Пришли его сюда.")
        return True

    if step in ("code", "password"):
        client = context.user_data.get("add_client")
        phone = context.user_data.get("add_phone")
        if client is None or not phone:
            await _cancel_add_account(context)
            await _send(context, chat_id, "Сессия потеряна. Начни заново: /add")
            return True

        from telethon.errors import (
            FloodWaitError,
            PasswordHashInvalidError,
            PhoneCodeExpiredError,
            PhoneCodeInvalidError,
            SessionPasswordNeededError,
        )

        if step == "code":
            code = text.replace(" ", "").replace("-", "").replace(".", "").strip()
            try:
                await client.sign_in(phone, code)
            except SessionPasswordNeededError:
                context.user_data["add_step"] = "password"
                await _send(context, chat_id, "Включён пароль 2FA. Пришли его.")
                return True
            except PhoneCodeInvalidError:
                await _send(context, chat_id, "Код неверный. Пришли ещё раз.")
                return True
            except PhoneCodeExpiredError:
                await _cancel_add_account(context)
                await _send(context, chat_id, "Код истёк. Начни заново: /add")
                return True
            except FloodWaitError as exc:
                await _cancel_add_account(context)
                await _send(
                    context, chat_id, f"Telegram придержал на {exc.seconds} с. Попробуй позже."
                )
                return True
            except Exception as exc:
                await _cancel_add_account(context)
                logger.warning("Не вошёл по коду: %s", type(exc).__name__)
                await _send(context, chat_id, "Не вошёл. Попробуй заново: /add")
                return True
        else:  # password
            try:
                await client.sign_in(password=text)
            except PasswordHashInvalidError:
                await _send(context, chat_id, "Пароль неверный. Пришли ещё раз.")
                return True
            except FloodWaitError as exc:
                await _cancel_add_account(context)
                await _send(
                    context, chat_id, f"Telegram придержал на {exc.seconds} с. Попробуй позже."
                )
                return True
            except Exception as exc:
                await _cancel_add_account(context)
                logger.warning("Не вошёл по паролю: %s", type(exc).__name__)
                await _send(context, chat_id, "Не вошёл. Попробуй заново: /add")
                return True

        await _finish_add_account(context, chat_id, client, phone)
        return True

    return False


async def _post_init(application: Application) -> None:
    """Поднять пул аккаунтов при старте бота."""
    quota.init_db()

    # Сессии из облака: у бесплатного контейнера нет постоянного диска, и без
    # этого аккаунты пропадали бы при каждой пересборке.
    try:
        restored = await asyncio.to_thread(store.restore_sessions)
        if restored:
            logger.info("Восстановил сессий из облака: %d", restored)
    except Exception:
        logger.exception("Не удалось скачать сессии из облака")

    pool = AccountPool()
    try:
        await pool.start()
    except Exception:
        logger.exception("Не удалось поднять аккаунты — проверяю через t.me")
    application.bot_data["pool"] = pool
    await _setup_webhook(application)


async def _setup_webhook(application: Application) -> None:
    """Поставить или снять вебхук по режиму бота.

    В режиме webhook бот не опрашивает Telegram сам: обновления приходят
    POST-запросом и заодно будят спящий контейнер. В режиме polling вебхук
    снимаем — иначе Telegram не отдавал бы обновления через getUpdates.
    """
    mode = os.environ.get("TELEGRAM_MODE", "polling").strip().lower()
    if mode != "webhook":
        try:
            await application.bot.delete_webhook()
        except Exception:
            logger.debug("Вебхук не снят (или его не было)", exc_info=True)
        return

    url = os.environ.get("TELEGRAM_WEBHOOK_URL") or (
        os.environ.get("APP_URL", "").rstrip("/") + "/telegram/webhook"
    )
    if not url:
        logger.warning("Режим webhook, но TELEGRAM_WEBHOOK_URL не задан")
        return
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET") or None
    await application.bot.set_webhook(url, secret_token=secret)
    logger.info("Вебхук установлен: %s", url)


async def _post_shutdown(application: Application) -> None:
    """Отключить аккаунты, когда бот завершается."""
    pool = application.bot_data.get("pool")
    if isinstance(pool, AccountPool):
        await pool.stop()


def _serve_web(application: Application, loop: asyncio.AbstractEventLoop) -> None:
    """Крутить веб-сервер в отдельном потоке: Flask блокирующий."""
    from app.web import serve

    try:
        serve(application, loop)
    except Exception:
        logger.exception("Веб-сервер упал")
        os._exit(1)


def main() -> None:
    """Запустить бота: long polling или webhook по TELEGRAM_MODE."""
    mode = os.environ.get("TELEGRAM_MODE", "polling").strip().lower()

    # На хостинге контейнер обязан слушать порт, иначе площадка считает его
    # упавшим. SPACE_ID выставляет сама Hugging Face Spaces, локально его нет.
    if os.environ.get("SPACE_ID"):
        start_health(7860)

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
            .post_init(_post_init)
            .post_shutdown(_post_shutdown)
            .build()
        )
        application.add_handler(CommandHandler("start", start))
        application.add_handler(CommandHandler("check", check_one))
        application.add_handler(CommandHandler("add", add_account))
        application.add_handler(CommandHandler("status", status))
        application.add_handler(CommandHandler("ad", admin_quota))
        application.add_handler(CallbackQueryHandler(stop_search, pattern="^stop$"))
        application.add_handler(MessageHandler(filters.Document.ALL, on_document))
        application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_text))
        application.add_error_handler(on_error)

        if mode == "webhook":
            loop.run_until_complete(application.initialize())
            loop.run_until_complete(application.start())
            threading.Thread(
                target=_serve_web, args=(application, loop), daemon=True
            ).start()
            logger.info("Бот запущен в режиме webhook")
            try:
                loop.run_forever()
            finally:
                loop.run_until_complete(application.stop())
                loop.run_until_complete(application.shutdown())
        else:
            logger.info("Бот запущен")
            application.run_polling(allowed_updates=Update.ALL_TYPES)
    except KeyboardInterrupt:
        logger.info("Бот остановлен")
    finally:
        loop.close()


if __name__ == "__main__":
    main()