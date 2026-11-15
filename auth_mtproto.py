# -*- coding: utf-8 -*-
"""Разовый вход в Telegram через MTProto (для проверки юзернеймов).

Запуск: python auth_mtproto.py

Спросит телефон, код из Telegram и (если включён) пароль 2FA. Сессия
сохранится в sessions/<телефон>.session — вводить код больше не нужно.
Можно добавить несколько аккаунтов: после входа скрипт спросит телефон снова,
выход — пустая строка (Enter).
"""

import asyncio
import logging

from app.mtproto_check import _load_keys
from app.sessions import SESSION_DIR

logging.basicConfig(format="%(asctime)s %(levelname)s: %(message)s", level=logging.INFO)
logger = logging.getLogger("auth")


async def _add_one(api_id: int, api_hash: str, phone: str) -> bool:
    """Войти одним аккаунтом и сохранить сессию в папку sessions/."""
    from telethon import TelegramClient

    client = TelegramClient(str(SESSION_DIR / phone), api_id, api_hash)
    try:
        await client.start(phone=phone)
        me = await client.get_me()
        # Личные данные в логи не пишем: только id аккаунта.
        logger.info("Аккаунт id %s сохранён в sessions/%s.session", me.id, phone)
        return True
    except Exception as exc:
        logger.warning("Не вошёл в аккаунт: %s", type(exc).__name__)
        return False
    finally:
        try:
            await client.disconnect()
        except Exception:
            pass


async def main() -> None:
    """Войти в аккаунты по очереди, пока не надоест."""
    api_id, api_hash = _load_keys()
    SESSION_DIR.mkdir(parents=True, exist_ok=True)

    while True:
        phone = input("Телефон в формате +380XXXXXXXXX (Enter — выход): ").strip()
        if not phone:
            break
        if not phone.startswith("+"):
            phone = "+" + phone
        await _add_one(api_id, api_hash, phone)

    logger.info("Готово. Список аккаунтов: sessions/")


if __name__ == "__main__":
    asyncio.run(main())