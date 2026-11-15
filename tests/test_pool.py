# -*- coding: utf-8 -*-
"""Пул аккаунтов: очередь проверок и резерв при придержке.

Запуск: python -m pytest tests/ -q
"""

import asyncio
from pathlib import Path

import pytest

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


def test_all_names_go_through_first_account(monkeypatch):
    """Пока первый аккаунт отвечает — остальные не трогаем."""
    first, second = _Client("acc0"), _Client("acc1")
    calls: list[str] = []

    async def check(client, usernames, on_result=None, delay=0):
        calls.extend(usernames)
        for username in usernames:
            if on_result:
                on_result(username, True)
        return list(usernames)

    monkeypatch.setattr(pool_module, "check_many", check)

    pool = _pool([first, second])
    free = asyncio.run(pool.check_many(["aa", "bb", "cc"]))

    assert free == ["aa", "bb", "cc"]
    assert calls == ["aa", "bb", "cc"]


def test_flooded_account_hands_names_to_next(monkeypatch):
    """Придержанный аккаунт передаёт непроверенные имена следующему."""
    first, second = _Client("acc0"), _Client("acc1")
    checked_by: dict[str, list[str]] = {"acc0": [], "acc1": []}

    async def check(client, usernames, on_result=None, delay=0):
        if client.name == "acc0":
            # Первое имя успел, на втором Telegram придержал.
            if on_result:
                on_result(usernames[0], True)
            raise FloodLimited(3600)
        for username in usernames:
            checked_by["acc1"].append(username)
            if on_result:
                on_result(username, True)
        return list(usernames)

    monkeypatch.setattr(pool_module, "check_many", check)

    pool = _pool([first, second])
    free = asyncio.run(pool.check_many(["aa", "bb", "cc"]))

    assert free == ["aa", "bb", "cc"]
    assert checked_by["acc1"] == ["bb", "cc"]


def test_all_accounts_flooded_raises(monkeypatch):
    """Если придержаны все аккаунты — наверх уходит FloodLimited."""
    first, second = _Client("acc0"), _Client("acc1")

    async def check(client, usernames, on_result=None, delay=0):
        raise FloodLimited(3600)

    monkeypatch.setattr(pool_module, "check_many", check)

    pool = _pool([first, second])
    with pytest.raises(FloodLimited):
        asyncio.run(pool.check_many(["aa"]))

    assert pool.blocked_seconds() > 0
    assert pool.is_alive() is False


def test_dead_account_is_dropped(monkeypatch):
    """Аккаунт, который отвалился, больше не участвует в проверках."""
    first, second = _Client("acc0"), _Client("acc1")

    async def check(client, usernames, on_result=None, delay=0):
        if client.name == "acc0":
            raise RuntimeError("сессия мертва")
        for username in usernames:
            if on_result:
                on_result(username, True)
        return list(usernames)

    monkeypatch.setattr(pool_module, "check_many", check)

    pool = _pool([first, second])
    free = asyncio.run(pool.check_many(["aa", "bb"]))

    assert free == ["aa", "bb"]
    assert pool.alive_count == 1
    assert first.disconnected is True


def test_blocked_account_is_skipped_then_recovers():
    """Придержанный аккаунт пропускают, после срока — снова берут."""
    import time

    first = _Client("acc0")
    pool = _pool([first])

    pool._blocked[0] = time.monotonic() + 3600
    assert pool.is_alive() is False
    assert pool.blocked_seconds() > 3000

    # Срок придержки прошёл.
    pool._blocked[0] = time.monotonic() - 1
    assert pool.is_alive() is True
    assert pool._pick() == 0