# -*- coding: utf-8 -*-
"""Пул Telethon-аккаунтов для точной проверки юзернеймов.

Имена проверяются **по одному**: Telegram лимитирует account.checkUsername на
аккаунт, и пачка запросов без паузы кончается придержкой. Аккаунты идут по
кругу, у каждого своя пауза MTPROTO_DELAY между запросами. Когда один всё же
придержан (FloodWait), имя уходит следующему, а сам он выбывает на свой срок.

Если аккаунт мёртв (сессия отозвана, ключ не подошёл) — он выбывает до конца
работы бота. Если придержаны все, наверх уходит FloodLimited.

Запуск: бот поднимает пул при старте (post_init), отдельно запускать не нужно.
"""

from __future__ import annotations

import asyncio
import logging
import random
import time

from app.config import MTPROTO_DELAY
from app.mtproto_check import FloodLimited, is_free, make_client
from app.sessions import Account, list_accounts

logger = logging.getLogger("username-bot.pool")

# Пауза сверх срока придержки: Telegram отпускает чуть позже, чем обещал.
FLOOD_EXTRA_PAUSE = 60


async def _safe_disconnect(client) -> None:
    """Отключить клиент, не уронив бота ошибкой сети."""
    try:
        await client.disconnect()
    except Exception:
        pass


class AccountPool:
    """Несколько Telethon-аккаунтов: одновременная проверка, резерв при придержке."""

    def __init__(self, accounts: list[Account] | None = None) -> None:
        self.accounts = list(accounts) if accounts is not None else list_accounts()
        # Индекс аккаунта -> запущенный клиент.
        self._clients: dict[int, object] = {}
        # Индекс аккаунта -> до какого момента его нельзя беспокоить.
        self._blocked: dict[int, float] = {}
        # Аккаунты, которые больше не отвесят (сессия мертва).
        self._dead: set[int] = set()
        self._lock = asyncio.Lock()
        self._check_lock = asyncio.Lock()
        # Индекс аккаунта -> когда его можно спросить снова.
        self._next_at: dict[int, float] = {}
        # С какого аккаунта начинаем следующий круг проверок.
        self._rr = 0
        self._started = False

    # ---------- Состояние ----------

    @property
    def started(self) -> bool:
        """Был ли пул уже поднят."""
        return self._started

    @property
    def alive_count(self) -> int:
        """Сколько аккаунтов сейчас на связи."""
        return len(self._clients)

    def is_alive(self) -> bool:
        """Есть ли аккаунт, через которого можно проверять прямо сейчас."""
        return self._pick() is not None

    def blocked_seconds(self) -> int:
        """Сколько секунд ждать, если проверять пока нельзя (0 — можно)."""
        if not self._blocked:
            return 0
        return max(0, int(min(self._blocked.values()) - time.monotonic()))

    # ---------- Запуск ----------

    async def start(self) -> None:
        """Подключить все сессии из папки sessions/."""
        async with self._lock:
            if self._started:
                return
            self._started = True

        for index, account in enumerate(self.accounts):
            client = make_client(account)
            try:
                await client.connect()
                authorized = await client.is_user_authorized()
            except Exception as exc:
                logger.warning(
                    "Аккаунт %s: не подключился (%s)", account.title, type(exc).__name__
                )
                await _safe_disconnect(client)
                continue
            if not authorized:
                logger.warning("Аккаунт %s: сессия не авторизована", account.title)
                await _safe_disconnect(client)
                continue
            self._clients[index] = client

        logger.info("Аккаунтов на связи: %d из %d", len(self._clients), len(self.accounts))

    async def stop(self) -> None:
        """Отключить все клиенты (бот завершается)."""
        async with self._lock:
            self._started = False
            clients = list(self._clients.values())
            self._clients.clear()
        for client in clients:
            await _safe_disconnect(client)

    async def add_account(self, account: Account) -> bool:
        """Подключить новый аккаунт на лету (аккаунт пришёл файлом в чат).

        :return: True, если аккаунт авторизован и встал в строй.
        """
        # Свободный индекс, который ещё не занят и не в мёртвых.
        index = 0
        while index in self._clients or index in self._dead:
            index += 1

        client = make_client(account)
        try:
            await client.connect()
            authorized = await client.is_user_authorized()
        except Exception as exc:
            logger.warning(
                "Аккаунт %s: не подключился (%s)", account.title, type(exc).__name__
            )
            await _safe_disconnect(client)
            return False
        if not authorized:
            logger.warning("Аккаунт %s: сессия не авторизована", account.title)
            await _safe_disconnect(client)
            return False

        # Слот мог освободиться (аккаунт отвалился при старте или позже) —
        # тогда новый аккаунт занимает именно его, чтобы индекс в accounts
        # совпадал с индексом клиента.
        if index < len(self.accounts):
            self.accounts[index] = account
        else:
            self.accounts.append(account)
        self._clients[index] = client
        logger.info("Аккаунт %s добавлен, на связи: %d", account.title, len(self._clients))
        return True

    # ---------- Проверка ----------

    def _pick(self) -> int | None:
        """Первый аккаунт, через который можно проверять сейчас."""
        now = time.monotonic()
        for index in self._clients:
            if index in self._dead:
                continue
            if self._blocked.get(index, 0.0) > now:
                continue
            return index
        return None

    def _block(self, index: int, seconds: int) -> None:
        """Отложить аккаунт на срок придержки."""
        self._blocked[index] = time.monotonic() + seconds + FLOOD_EXTRA_PAUSE

    def _drop(self, index: int) -> None:
        """Убрать аккаунт: он больше не отвечает."""
        self._dead.add(index)
        self._blocked.pop(index, None)
        client = self._clients.pop(index, None)
        if client is not None:
            asyncio.ensure_future(_safe_disconnect(client))

    async def _worker(
        self,
        index: int,
        client,
        queue: asyncio.Queue,
        free: list[str],
        on_result,
    ) -> None:
        """Проверять имена из очереди, пока они не кончатся или не придержат."""
        while True:
            try:
                username = queue.get_nowait()
            except asyncio.QueueEmpty:
                return

            try:
                ok = await is_free(client, username)
            except Exception as exc:
                if type(exc).__name__ == "FloodWaitError":
                    # Придержка — не «занято»: вернуть имя и уступить очередь.
                    queue.put_nowait(username)
                    self._block(index, getattr(exc, "seconds", 60))
                    logger.warning(
                        "Аккаунт %s придержан на %d с — передаю имена остальным",
                        self.accounts[index].title,
                        getattr(exc, "seconds", 60),
                    )
                    return
                logger.warning(
                    "Аккаунт %s выбыл: %s", self.accounts[index].title, type(exc).__name__
                )
                # Имя не проверено — пусть его попробует другой аккаунт.
                queue.put_nowait(username)
                self._drop(index)
                return

            if on_result is not None:
                on_result(username, ok)
            if ok:
                free.append(username)

            if MTPROTO_DELAY:
                await asyncio.sleep(MTPROTO_DELAY + random.uniform(0, MTPROTO_DELAY / 2))

    async def check_many(self, usernames: list[str], on_result=None) -> list[str]:
        """Проверить имена: все аккаунты разом, каждый берёт из общей очереди.

        :param on_result: функция(username, ok) — вызывается после каждой проверки.
        :return: список свободных имён (без @).
        :raises FloodLimited: придержаны все аккаунты, имена остались в очереди.
        """
        # Два поиска разом проверяли бы одни и те же аккаунты и уложили их
        # в придержку: очередь на весь пул.
        async with self._check_lock:
            return await self._check_many(usernames, on_result)

    async def check_one(self, username: str, on_result=None) -> bool:
        """Проверить одно имя: по одному аккаунту за раз, а не пачкой.

        Аккаунты идут по кругу, у каждого своя пауза MTPROTO_DELAY между
        запросами. Если проверяющий придержан или мёртв — имя уходит следующему.

        :param on_result: функция(username, ok) — вызывается после проверки.
        :return: True, если имя свободно.
        :raises FloodLimited: проверять некому (все придержаны или мертвы).
        """
        async with self._check_lock:
            return await self._check_one(username, on_result)

    async def _check_one(self, username: str, on_result=None) -> bool:
        """Проверка одного имени без блокировки (её держит check_one)."""
        order = sorted(self._clients)
        start = self._rr
        for step in range(len(order)):
            index = order[(start + step) % len(order)]
            if index in self._dead:
                continue
            if self._blocked.get(index, 0.0) > time.monotonic():
                continue
            client = self._clients[index]

            # Пауза на этом аккаунте: Telegram считает лимит по аккаунту.
            wait = self._next_at.get(index, 0.0) - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)

            try:
                ok = await is_free(client, username)
            except Exception as exc:
                if type(exc).__name__ == "FloodWaitError":
                    self._block(index, getattr(exc, "seconds", 60))
                    logger.warning(
                        "Аккаунт %s придержан на %d с — имя проверяет следующий",
                        self.accounts[index].title,
                        getattr(exc, "seconds", 60),
                    )
                    continue
                logger.warning(
                    "Аккаунт %s выбыл: %s", self.accounts[index].title, type(exc).__name__
                )
                self._drop(index)
                continue

            self._next_at[index] = time.monotonic() + MTPROTO_DELAY
            self._rr = (start + step + 1) % len(order)
            if on_result is not None:
                on_result(username, ok)
            return ok

        raise FloodLimited(max(self.blocked_seconds(), 1))

    async def _check_many(self, usernames: list[str], on_result=None) -> list[str]:
        """Проверка без блокировки (её держит check_many)."""
        queue: asyncio.Queue = asyncio.Queue()
        for username in usernames:
            queue.put_nowait(username)

        free: list[str] = []
        now = time.monotonic()
        workers = [
            asyncio.create_task(self._worker(index, client, queue, free, on_result))
            for index, client in self._clients.items()
            if index not in self._dead and self._blocked.get(index, 0.0) <= now
        ]

        if not workers:
            raise FloodLimited(max(self.blocked_seconds(), 1))

        await asyncio.gather(*workers)

        if not queue.empty():
            # Все аккаунты придержаны — пусть вызывающий проверит пачку иначе.
            raise FloodLimited(max(self.blocked_seconds(), 1))
        return free