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

import os
from pathlib import Path

from app.config import ROOT_DIR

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
            # Формат: первая строка — api_id, вторая — api_hash.
            lines = KEYS_FILE.read_text(encoding="utf-8").splitlines()
            if len(lines) >= 2:
                api_id = api_id or lines[0].strip()
                api_hash = api_hash or lines[1].strip()
    if not api_id or not api_hash:
        raise RuntimeError(
            "Нет ключей MTProto. Получи api_id и api_hash на https://my.telegram.org "
            "и положи их в mtproto_keys.txt (две строки) или в переменные окружения "
            "TELETHON_API_ID и TELETHON_API_HASH."
        )
    return int(api_id), api_hash


def make_client():
    """Создать клиент Telethon с сохранённой сессией."""
    from telethon import TelegramClient

    api_id, api_hash = _load_keys()
    return TelegramClient(str(SESSION_PATH), api_id, api_hash)


def is_free(client, username: str) -> bool:
    """Свободно ли имя по мнению Telegram (account.checkUsername).

    :param client: уже запущенный клиент Telethon.
    :param username: имя без @.
    """
    from telethon.tl.functions.account import CheckUsernameRequest

    return bool(client(CheckUsernameRequest(username)))


def check_many(client, usernames: list[str], on_result=None) -> list[str]:
    """Вернуть список свободных имён из списка (по одному, последовательно)."""
    free: list[str] = []
    for username in usernames:
        try:
            ok = is_free(client, username)
        except Exception:
            ok = False
        if on_result:
            on_result(username, ok)
        if ok:
            free.append(username)
    return free