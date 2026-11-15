# -*- coding: utf-8 -*-
"""Пул аккаунтов: одновременная проверка и резерв при придержке.

Запуск: python -m pytest tests/ -q
"""

import asyncio
import time
from pathlib import Path

import pytest
from telethon.errors import FloodWaitError

from app import pool as pool_module
from app.mtproto_check import FloodLimited
from app.pool import AccountPool
from app.sessions import Account


class _Client:
    """Клиент-заглушка: отличаем аккаунты по имени."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.disconnected = False

    async def disconnect(self) -> None:
        self.disconnected = True


def _account(index: int) -> Account:
    return Account(Path(f"sessions/{index}"), 2040, "hash", f"acc{index}")


def _pool(clients: list[_Client]) -> AccountPool:
    """Пул с уже поднятыми клиентами (без Telethon)."""
    pool = AccountPool([_account(index) for index in range(len(clients))])
    pool._clients = dict(enumerate(clients))
    pool._started = True
    return pool


def test_all_accounts_check_together(monkeypatch):
    """Имена разбирают все аккаунты разом — каждый свою порцию."""
    first, second = _Client("acc0"), _Client("acc1")
    calls: list[tuple[str, str]] = []

    async def check(client, username):
        calls.append((client.name, username))
        return True

    monkeypatch.setattr(pool_module, "is_free", check)

    pool = _pool([first, second])
    free = asyncio.run(pool.check_many(["aa", "bb", "cc", "dd"]))

    assert sorted(free) == ["aa", "bb", "cc", "dd"]
    # Все имена проверены, и поучаствовали оба аккаунта.
    assert sorted(name for _, name in calls) == ["aa", "bb", "cc", "dd"]
    assert {client for client, _ in calls} == {"acc0", "acc1"}


def test_flooded_account_hands_names_to_others(monkeypatch):
    """Придержанный аккаунт возвращает имя в очередь, остальные продолжают."""
    first, second = _Client("acc0"), _Client("acc1")
    checked_by: dict[str, list[str]] = {"acc0": [], "acc1": []}

    async def check(client, username):
        if client.name == "acc0":
            raise FloodWaitError(None, 3600)
        checked_by["acc1"].append(username)
        return True

    monkeypatch.setattr(pool_module, "is_free", check)

    pool = _pool([first, second])
    free = asyncio.run(pool.check_many(["aa", "bb", "cc"]))

    assert sorted(free) == ["aa", "bb", "cc"]
    assert sorted(checked_by["acc1"]) == ["aa", "bb", "cc"]


def test_all_accounts_flooded_raises(monkeypatch):
    """Если придержаны все аккаунты — наверх уходит FloodLimited."""
    first, second = _Client("acc0"), _Client("acc1")

    async def check(client, username):
        raise FloodWaitError(None, 3600)

    monkeypatch.setattr(pool_module, "is_free", check)

    pool = _pool([first, second])
    with pytest.raises(FloodLimited):
        asyncio.run(pool.check_many(["aa", "bb"]))

    assert pool.blocked_seconds() > 0
    assert pool.is_alive() is False


def test_dead_account_is_dropped(monkeypatch):
    """Аккаунт, который отвалился, больше не участвует в проверках."""
    first, second = _Client("acc0"), _Client("acc1")

    async def check(client, username):
        if client.name == "acc0":
            raise RuntimeError("сессия мертва")
        return True

    monkeypatch.setattr(pool_module, "is_free", check)

    pool = _pool([first, second])
    free = asyncio.run(pool.check_many(["aa", "bb"]))

    assert sorted(free) == ["aa", "bb"]
    assert pool.alive_count == 1
    assert first.disconnected is True


def test_blocked_account_is_skipped_then_recovers():
    """Придержанный аккаунт пропускают, после срока — снова берут."""
    first = _Client("acc0")
    pool = _pool([first])

    pool._blocked[0] = time.monotonic() + 3600
    assert pool.is_alive() is False
    assert pool.blocked_seconds() > 3000

    # Срок придержки прошёл.
    pool._blocked[0] = time.monotonic() - 1
    assert pool.is_alive() is True
    assert pool._pick() == 0