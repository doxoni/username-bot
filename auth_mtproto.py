# -*- coding: utf-8 -*-
"""Разовый вход в Telegram через MTProto (для проверки юзернеймов).

Запуск: python auth_mtproto.py
Попросит телефон, код из Telegram и (если включён) пароль 2FA.
Сессия сохранится в mtproto_session.session — дальше бот входит без кода.
"""

import asyncio
import logging

from app.mtproto_check import make_client

logging.basicConfig(format="%(asctime)s %(levelname)s: %(message)s", level=logging.INFO)
logger = logging.getLogger("auth")


async def main() -> None:
    """Войти в аккаунт и сохранить сессию."""
    client = make_client()
    await client.start()
    me = await client.get_me()
    logger.info("Вошёл как %s (id %s)", me.first_name, me.id)
    logger.info("Сессия сохранена — код больше не нужен.")
    await client.disconnect()


if __name__ == "__main__":
    asyncio.run(main())