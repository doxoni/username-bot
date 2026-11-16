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


def test_check_one_uses_single_account_at_a_time(monkeypatch):
    """check_one проверяет по одному имени и ждёт паузу на аккаунте."""
    first, second = _Client("acc0"), _Client("acc1")
    calls: list[str] = []

    async def check(client, username):
        calls.append(client.name)
        return True

    monkeypatch.setattr(pool_module, "is_free", check)
    monkeypatch.setattr(pool_module, "MTPROTO_DELAY", 0)

    pool = _pool([first, second])
    assert asyncio.run(pool.check_one("aa")) is True
    # Второе имя уходит второму аккаунту: пауза у первого ещё не вышла.
    assert asyncio.run(pool.check_one("bb")) is True
    assert calls == ["acc0", "acc1"]


def test_check_one_hands_name_to_next_when_flooded(monkeypatch):
    """Придержанный аккаунт уступает имя следующему, а не теряет его."""
    first, second = _Client("acc0"), _Client("acc1")

    async def check(client, username):
        if client.name == "acc0":
            raise FloodWaitError(None, 3600)
        return True

    monkeypatch.setattr(pool_module, "is_free", check)
    monkeypatch.setattr(pool_module, "MTPROTO_DELAY", 0)

    pool = _pool([first, second])
    assert asyncio.run(pool.check_one("aa")) is True
    assert pool.is_alive() is True
    assert pool._rr == 0


def test_check_one_raises_when_all_flooded(monkeypatch):
    """Если проверять некому — наверх уходит FloodLimited."""
    first = _Client("acc0")

    async def check(client, username):
        raise FloodWaitError(None, 3600)

    monkeypatch.setattr(pool_module, "is_free", check)
    monkeypatch.setattr(pool_module, "MTPROTO_DELAY", 0)

    pool = _pool([first])
    with pytest.raises(FloodLimited):
        asyncio.run(pool.check_one("aa"))


def test_check_one_waits_for_delay(monkeypatch):
    """Между запросами к одному аккаунту держим паузу MTPROTO_DELAY."""
    first = _Client("acc0")
    sleeps: list[float] = []

    async def check(client, username):
        return True

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    monkeypatch.setattr(pool_module, "is_free", check)
    monkeypatch.setattr(pool_module, "MTPROTO_DELAY", 10)
    monkeypatch.setattr(pool_module.asyncio, "sleep", fake_sleep)

    pool = _pool([first])
    asyncio.run(pool.check_one("aa"))
    assert sleeps == []  # первый запрос — без ожидания
    asyncio.run(pool.check_one("bb"))
    assert sleeps and 9 < sleeps[0] <= 10

# ---------- Добавление аккаунта на лету ----------
class _NewClient:
    """Клиент для add_account: отвечает, авторизован он или нет."""

    def __init__(self, authorized: bool) -> None:
        self.authorized = authorized
        self.disconnected = False

    async def connect(self) -> None:
        return None

    async def is_user_authorized(self) -> bool:
        return self.authorized

    async def disconnect(self) -> None:
        self.disconnected = True


def test_add_account_joins_pool(monkeypatch):
    """Новый аккаунт подключается и встаёт в строй."""
    client = _NewClient(authorized=True)
    monkeypatch.setattr(pool_module, "make_client", lambda account: client)

    pool = _pool([_Client("acc0")])
    added = asyncio.run(pool.add_account(_account(9)))

    assert added is True
    assert pool.alive_count == 2
    assert pool.is_alive() is True


def test_add_account_rejects_unauthorized(monkeypatch):
    """Отозванная сессия не встаёт в строй, но и не роняет пул."""
    client = _NewClient(authorized=False)
    monkeypatch.setattr(pool_module, "make_client", lambda account: client)

    pool = _pool([_Client("acc0")])
    added = asyncio.run(pool.add_account(_account(9)))

    assert added is False
    assert pool.alive_count == 1


def test_add_account_fills_gap_from_failed_start(monkeypatch):
    """Новый аккаунт занимает слот отвалившегося, а не конец списка.

    Иначе индекс клиента не совпадёт с индексом аккаунта и в логах будет
    чужой title.
    """
    pool = AccountPool([_account(0), _account(1), _account(2)])
    pool._clients = {0: _Client("acc0"), 2: _Client("acc2")}
    pool._started = True

    client = _NewClient(authorized=True)
    monkeypatch.setattr(pool_module, "make_client", lambda account: client)

    assert asyncio.run(pool.add_account(_account(9))) is True
    assert pool.alive_count == 3
    assert pool.accounts[1].title == "acc9"
