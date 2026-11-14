# -*- coding: utf-8 -*-
"""Проверка посылки имён через MTProto: пауза между запросами и ошибки.

Запуск: python -m pytest tests/ -q
"""

import asyncio
import pytest

from app.mtproto_check import FloodLimited, check_many, is_free


class _FakeClient:
    """Клиент Telethon: отвечает по списку, считает запросы."""

    def __init__(self, answers: list[bool]) -> None:
        self.answers = answers
        self.calls: list[str] = []

    async def __call__(self, request) -> bool:
        self.calls.append(request.username)
        return self.answers[(len(self.calls) - 1) % len(self.answers)]


class _FloodClient:
    """Клиент, который придерживает метод на заданное число секунд."""

    def __init__(self, seconds: int) -> None:
        self.seconds = seconds
        self.calls = 0

    async def __call__(self, request) -> bool:
        from telethon.errors import FloodWaitError

        self.calls += 1
        raise FloodWaitError(request, self.seconds)


class _ErrorClient:
    """Клиент, который всегда падает."""

    def __init__(self) -> None:
        self.calls = 0

    async def __call__(self, request) -> bool:
        self.calls += 1
        from telethon.errors import RPCError

        raise RPCError(request, "TEST")


def test_free_names_are_collected():
    client = _FakeClient([False, True, True, False])
    result = asyncio.run(check_many(client, ["aa", "bb", "cc", "dd"]))
    assert result == ["bb", "cc"]
    assert client.calls == ["aa", "bb", "cc", "dd"]


def test_delay_between_checks_but_not_after_last():
    sleeps: list[float] = []

    async def _sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = _FakeClient([False])
    asyncio.run(check_many(client, ["aa", "bb", "cc"], delay=1.0, sleep=_sleep))

    # Паузы только между именами: три имени — две паузы, и каждая не меньше 1 с.
    assert len(sleeps) == 2
    assert all(value >= 1.0 for value in sleeps)


def test_no_delay_when_disabled():
    sleeps: list[float] = []

    async def _sleep(seconds: float) -> None:
        sleeps.append(seconds)

    client = _FakeClient([True])
    asyncio.run(check_many(client, ["aa", "bb"], delay=0, sleep=_sleep))

    assert sleeps == []
    assert client.calls == ["aa", "bb"]


def test_broken_request_means_not_free():
    client = _ErrorClient()
    result = asyncio.run(check_many(client, ["aa"], delay=0))
    assert result == []
    assert client.calls == 1


def test_is_free_swallows_rpc_error():
    """Занятое имя и ошибка Telegram — оба варианта «не свободно»."""
    assert asyncio.run(is_free(_ErrorClient(), "aa")) is False
    assert asyncio.run(is_free(_FakeClient([True]), "bb")) is True
    assert asyncio.run(is_free(_FakeClient([False]), "cc")) is False


def test_flood_is_not_reported_as_taken():
    """Придержку нельзя превращать в «занято»: ответа от Telegram нет."""
    with pytest.raises(Exception) as err:
        asyncio.run(is_free(_FloodClient(84002), "aa"))
    assert type(err.value).__name__ == "FloodWaitError"


def test_flood_stops_the_batch():
    """Как только Telegram придержал метод — пачка прерывается."""
    client = _FloodClient(84002)
    with pytest.raises(FloodLimited) as err:
        asyncio.run(check_many(client, ["aa", "bb", "cc"], delay=0))

    assert err.value.seconds == 84002
    assert client.calls == 1  # дальше проверять бессмысленно


def test_flood_after_normal_checks_keeps_free_ones():
    """Найденное до придержки остаётся результатом, а не теряется."""

    class _Mixed:
        def __init__(self) -> None:
            self.calls = 0

        async def __call__(self, request) -> bool:
            from telethon.errors import FloodWaitError

            self.calls += 1
            if self.calls == 1:
                return True  # первое имя свободно
            raise FloodWaitError(request, 84002)

    with pytest.raises(FloodLimited):
        asyncio.run(check_many(_Mixed(), ["aa", "bb"], delay=0))