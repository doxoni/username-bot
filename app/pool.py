# -*- coding: utf-8 -*-
"""Пул Telethon-аккаунтов для точной проверки юзернеймов.

Аккаунты проверяют имена по очереди. Telegram считает лимит на аккаунт: когда
один придержан (FloodWait), эстафету принимает следующий свободный. Пока
хоть один аккаунт не придержан, поиск идёт через MTProto и «призраков» нет.

Если аккаунт мёртв (сессия отозвана, ключ не подошёл) — он выбывает до конца
работы бота, остальные продолжают.

Запуск: бот поднимает пул при старте (post_init), отдельно запускать не нужно.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections import deque

from app.mtproto_check import FloodLimited, check_many, make_client
from app.sessions import Account, list_accounts

logger = logging.getLogger("username-bot.pool")

# Пауза сверх срока придержки: Telegram отпускает чуть позже, чем обещал.
FLOOD_EXTRA_PAUSE = 60

# Если срок придержки неизвестен — считаем, что час.
FALLBACK_FLOOD_SECONDS = 3600


async def _safe_disconnect(client) -> None:
    """Отключить клиент, не уронив бота ошибкой сети."""
    try:
        await client.disconnect()
    except Exception:
        pass


class AccountPool:
    """Несколько Telethon-аккаунтов: проверка по очереди, резерв при придержке."""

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

    async def check_many(self, usernames: list[str], on_result=None) -> list[str]:
        """Проверить имена по очереди аккаунтами.

        Придержанный аккаунт выбывает на свой срок, имена, которые он не успел
        проверить, достаются следующему. Если придержаны все — наверх уходит
        FloodLimited с ближайшим сроком.

        :param on_result: функция(username, ok) — вызывается после каждой проверки.
        :return: список свободных имён (без @).
        """
        # Два поиска разом проверяли бы имена через один аккаунт и уложили
        # его в придержку: очередь на весь пул.
        async with self._check_lock:
            return await self._check_many(usernames, on_result)

    async def _check_many(self, usernames: list[str], on_result=None) -> list[str]:
        """Проверка без блокировки (её держит check_many)."""
        pending = deque(usernames)
        free: list[str] = []

        while pending:
            index = self._pick()
            if index is None:
                raise FloodLimited(max(self.blocked_seconds(), 1))

            batch = list(pending)
            checked = 0
            # Что аккаунт успел найти до придержки: терять нельзя.
            found_here: list[str] = []

            def note(username: str, ok: bool) -> None:
                nonlocal checked
                checked += 1
                if ok:
                    found_here.append(username)
                if on_result is not None:
                    on_result(username, ok)

            try:
                await check_many(self._clients[index], batch, on_result=note)
            except FloodLimited as exc:
                self._block(index, exc.seconds)
                logger.warning(
                    "Аккаунт %s придержан на %d с — передаю имена следующему",
                    self.accounts[index].title,
                    exc.seconds,
                )
                free.extend(found_here)
                for _ in range(checked):
                    pending.popleft()
                continue
            except Exception as exc:
                logger.warning(
                    "Аккаунт %s выбыл: %s", self.accounts[index].title, type(exc).__name__
                )
                self._drop(index)
                continue

            free.extend(found_here)
            pending.clear()

        return free