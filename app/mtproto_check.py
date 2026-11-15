# -*- coding: utf-8 -*-
"""Точная проверка юзернеймов через MTProto (вход по аккаунту).

Bot API (getChat) и страница t.me не отличают свободное имя от «призрака» —
имени, которое Telegram зарезервировал после удаления аккаунта: поставить его
нельзя («некорректная ссылка»), а все внешние проверки говорят «свободно».
MTProto-метод account.checkUsername даёт честный ответ.

Нужна разовая настройка:
  1. Получить api_id и api_hash на https://my.telegram.org (API development tools).
  2. Записать их в переменные окружения TELETHON_API_ID и TELETHON_API_HASH
     или в файл mtproto_keys.txt (он в .gitignore).
  3. Запустить `python auth_mtproto.py` и один раз войти: телефон + код.
Сессия сохранится в файл mtproto_session.session — вводить код больше не нужно.
"""

import asyncio
import logging
import os
import random
from pathlib import Path

from app.config import MTPROTO_DELAY, ROOT_DIR

logger = logging.getLogger("username-bot.mtp")

# Файл сессии Telethon (создаётся при первом входе).
SESSION_PATH = ROOT_DIR / "mtproto_session"

# Файл с ключами, если переменные окружения не заданы.
KEYS_FILE = ROOT_DIR / "mtproto_keys.txt"


def _load_keys() -> tuple[int, str]:
    """Достать api_id и api_hash из окружения или файла mtproto_keys.txt."""
    api_id = os.environ.get("TELETHON_API_ID", "").strip()
    api_hash = os.environ.get("TELETHON_API_HASH", "").strip()
    if not api_id or not api_hash:
        if KEYS_FILE.exists():
            # Понимает и «123 / hash», и «api_id 123» / «api_hash ...».
            for line in KEYS_FILE.read_text(encoding="utf-8").splitlines():
                parts = line.replace(":", " ").split()
                if not parts:
                    continue
                head = parts[0].lower()
                if head in ("api_id", "api", "id") and len(parts) > 1:
                    api_id = api_id or parts[-1]
                elif head in ("api_hash", "hash") and len(parts) > 1:
                    api_hash = api_hash or parts[-1]
                elif api_id is None or not api_id:
                    api_id = parts[-1]
                elif not api_hash:
                    api_hash = parts[-1]
    if not api_id or not api_hash or api_id == "api_id" or api_hash == "api_hash":
        raise RuntimeError(
            "Нет ключей MTProto. Получи api_id и api_hash на https://my.telegram.org "
            "и впиши их в mtproto_keys.txt (две строки: число и строка) "
            "или в переменные окружения TELETHON_API_ID и TELETHON_API_HASH."
        )
    try:
        api_id_int = int(api_id)
    except ValueError:
        raise RuntimeError(
            f"api_id должен быть числом, а в файле «{api_id}». "
            "Получи его на https://my.telegram.org."
        )
    return api_id_int, api_hash


def make_client(account=None):
    """Создать клиент Telethon с сохранённой сессией.

    :param account: аккаунт из app.sessions (файл сессии + ключи).
        Без него берётся старая сессия mtproto_session.session и ключи
        из окружения или mtproto_keys.txt.
    """
    from telethon import TelegramClient

    if account is not None:
        return TelegramClient(
            str(account.session_path), account.api_id, account.api_hash
        )

    api_id, api_hash = _load_keys()
    return TelegramClient(str(SESSION_PATH), api_id, api_hash)


class FloodLimited(Exception):
    """Telegram придержал проверку имён: метод временно недоступен.

    Не «имя занято», а «мы не знаем» — и это нельзя путать: иначе бот
    бодро считает занятым всё подряд и молчит о блокировке.
    """

    def __init__(self, seconds: int) -> None:
        super().__init__(f"Telegram придержал проверку имён на {seconds} с")
        self.seconds = seconds


async def is_free(client, username: str) -> bool:
    """Свободно ли имя по мнению Telegram (account.checkUsername).

    Ошибки Telegram (имя занято, невалидно, «можно купить») означают,
    что поставить его нельзя — считаем это «не свободно».
    Придержка (FloodWaitError) — не ответ, её пропускаем наружу.

    :param client: уже запущенный клиент Telethon.
    :param username: имя без @.
    :raises FloodWaitError: Telegram придержал метод, ответа нет.
    """
    from telethon.errors import FloodWaitError, RPCError
    from telethon.tl.functions.account import CheckUsernameRequest

    try:
        return bool(await client(CheckUsernameRequest(username)))
    except FloodWaitError:
        raise
    except RPCError:
        return False


async def check_many(
    client,
    usernames: list[str],
    on_result=None,
    delay: float = MTPROTO_DELAY,
    sleep=asyncio.sleep,
) -> list[str]:
    """Вернуть список свободных имён из списка (по одному, последовательно).

    Между запросами держим паузу: Telegram лимитирует account.checkUsername,
    и без паузы каждый второй запрос уходит в FLOOD_WAIT на 3-30 секунд.

    :param client: уже запущенный клиент Telethon.
    :param usernames: имена без @.
    :param on_result: функция(username, ok) — вызывается после каждой проверки.
    :param delay: пауза между запросами, секунды.
    :param sleep: функция паузы (подменяется в тестах).
    :raises FloodLimited: Telegram придержал метод, проверять нельзя.
    """
    from telethon.errors import FloodWaitError

    free: list[str] = []
    last = len(usernames) - 1
    for index, username in enumerate(usernames):
        try:
            ok = await is_free(client, username)
        except FloodWaitError as exc:
            # Придержку не превращаем в «занято»: прерываем пачку.
            raise FloodLimited(exc.seconds) from exc
        except Exception as exc:
            logger.warning("Не проверил @%s: %s", username, exc)
            ok = False
        if on_result:
            on_result(username, ok)
        if ok:
            free.append(username)
        # Пауза не нужна после последнего имени — пачку уже проверили.
        if delay and index < last:
            await sleep(delay + random.uniform(0, delay / 2))
    return free