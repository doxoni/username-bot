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

from app.checker import UsernameChecker
from app.config import (
    BOT_CONNECT_TIMEOUT,
    BOT_READ_TIMEOUT,
    BOT_WRITE_TIMEOUT,
    CHEAP_LIMIT,
    CHEAP_MAX_PRICE,
    MAX_CHECKS,
    PROGRESS_EVERY,
    SEND_RETRIES,
    SEND_RETRY_DELAY,
    load_token,
)
from app.fragment import (
    MIN_BID,
    SALE_PRICE,
    cheap_four_char as fragment_cheap_four,
    fetch as fragment_fetch,
    summary as fragment_summary,
)
from app.generator import generate
from app.mtproto_check import FloodLimited
from app.pool import AccountPool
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
    [["5 символов", "6 символов"], ["4 символа дешево"], ["Стоп"]],
    resize_keyboard=True,
    one_time_keyboard=False,
)

# Клавиатура покоя: после остановки «Стоп» не нужен.
KEYBOARD_IDLE = ReplyKeyboardMarkup(
    [["5 символов", "6 символов"], ["4 символа дешево"]],
    resize_keyboard=True,
    one_time_keyboard=False,
)

STOP_MARKUP = InlineKeyboardMarkup([[InlineKeyboardButton("Стоп", callback_data="stop")]])

WELCOME = (
    "Ищу свободные юзернеймы.\n\n"
    "1. Нажми «5 символов» или «6 символов».\n"
    "2. Напиши, сколько свободных имён найти.\n"
    "3. Бот проверит имена через Telegram и пришлёт найденные.\n\n"
    "Кнопка «4 символа дешево» — покажет 4-символьные юзернеймы с Fragment\n"
    "(fragment.com): бот спросит, до какой цены искать (в TON), и пришлёт\n"
    "список с ценами. Это не свободные имена, а выставленные на продажу лоты —\n"
    "их можно купить на Fragment.\n\n"
    "Остановить поиск — кнопка «Стоп» внизу или слово «стоп».\n\n"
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


async def _ask_cheap_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Спросить, до какой цены искать дешёвые 4-символьные лоты."""
    message = update.message
    if message is None:
        return
    if context.user_data.get("busy"):
        await _send(context, message.chat_id, "Поиск уже идёт. Останови кнопкой «Стоп».")
        return

    context.user_data["ask_cheap_price"] = True
    await message.reply_text(
        "До какой цены искать 4-символьные?\n"
        "Цены на Fragment в TON (не в долларах).\n"
        f"Напиши число в TON (например {CHEAP_MAX_PRICE}) или «все» — без ограничения."
    )


async def _cheap_four(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE,
    max_price: float | None,
) -> None:
    """Показать дешёвые 4-символьные юзернеймы с Fragment.

    Это не свободные имена, а лоты на продажу: бот просто собирает их
    с Fragment и присылает список с ценами. Квота не тратится.
    """
    message = update.message
    if message is None:
        return
    if context.user_data.get("busy"):
        await _send(context, message.chat_id, "Поиск уже идёт. Останови кнопкой «Стоп».")
        return

    label = f"до {_fmt_price(max_price)} TON" if max_price else "без ограничения цены"
    context.user_data["busy"] = True
    context.user_data["stop"] = False
    try:
        await _send(
            context,
            message.chat_id,
            f"Ищу 4-символьные на Fragment ({label})…",
        )
        records = await asyncio.to_thread(
            fragment_cheap_four, max_price, CHEAP_LIMIT
        )
        if not records:
            await _send(
                context, message.chat_id, "Ничего не нашёл.", reply_markup=KEYBOARD_IDLE
            )
            return

        lines = [f"4-символьные ({label}):"]
        for record in records:
            lines.append(f"• @{record.name} — {_fmt_price(record.price)} TON")
        lines.append(f"\nВсего: {len(records)}. Ссылка: https://fragment.com")
        await _send(
            context, message.chat_id, "\n".join(lines), reply_markup=KEYBOARD_IDLE
        )
    finally:
        context.user_data["busy"] = False
        context.user_data["stop"] = False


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
    """Реакция на кнопки длины, ввод числа и слово «стоп»."""
    if update.message is None:
        return
    text = (update.message.text or "").strip().lower()
    if text in ("стоп", "stop", "останови", "хватит"):
        context.user_data["stop"] = True
        await update.message.reply_text("⏹ Останавливаю…")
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

    if context.user_data.get("ask_cheap_price"):
        if text in ("все", "всё", "any", "0"):
            context.user_data.pop("ask_cheap_price", None)
            await _cheap_four(update, context, None)
            return
        digits = text.replace(" ", "").replace(",", "").replace(".", "")
        if not digits.isdigit() or int(digits) <= 0:
            await update.message.reply_text(
                "Напиши число в TON или «все».", reply_markup=KEYBOARD
            )
            return
        context.user_data.pop("ask_cheap_price", None)
        await _cheap_four(update, context, int(digits))
        return

    if text in ("5 символов", "5", "5 symbols"):
        context.user_data.pop("ask_cheap_price", None)
        await _ask_count(update, context, 5)
    elif text in ("6 символов", "6", "6 symbols"):
        context.user_data.pop("ask_cheap_price", None)
        await _ask_count(update, context, 6)
    elif text in ("4 символа дешево", "4 символа", "4 cheap", "дешевые 4"):
        context.user_data.pop("ask_length", None)
        await _ask_cheap_price(update, context)
    else:
        await update.message.reply_text(
            "Нажми кнопку «5 символов», «6 символов» или «4 символа дешево».",
            reply_markup=KEYBOARD,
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


async def _post_init(application: Application) -> None:
    """Поднять пул аккаунтов при старте бота."""
    quota.init_db()
    pool = AccountPool()
    try:
        await pool.start()
    except Exception:
        logger.exception("Не удалось поднять аккаунты — проверяю через t.me")
    application.bot_data["pool"] = pool


async def _post_shutdown(application: Application) -> None:
    """Отключить аккаунты, когда бот завершается."""
    pool = application.bot_data.get("pool")
    if isinstance(pool, AccountPool):
        await pool.stop()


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
            .post_init(_post_init)
            .post_shutdown(_post_shutdown)
            .build()
        )
        application.add_handler(CommandHandler("start", start))
        application.add_handler(CommandHandler("check", check_one))
        application.add_handler(CommandHandler("status", status))
        application.add_handler(CommandHandler("ad", admin_quota))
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