# -*- coding: utf-8 -*-
"""Уведомление админов о свободном 5-символьном имени.

Запуск: python -m pytest tests/ -q
"""

import asyncio
from types import SimpleNamespace

import bot
from app import quota


class _Bot:
    """Бот-заглушка: запоминает отправленные сообщения."""

    def __init__(self, fail: bool = False) -> None:
        self.sent: list[tuple[int, str]] = []
        self.fail = fail

    async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
        if self.fail:
            raise RuntimeError("нет чата")
        self.sent.append((chat_id, text))


def test_admins_get_notified(monkeypatch, tmp_path):
    monkeypatch.setattr(quota, "ADMINS_FILE", tmp_path / "admins.txt")
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    quota.set_admin(1)
    quota.set_admin(2)

    fake = _Bot()
    context = SimpleNamespace(bot=fake)

    asyncio.run(bot._notify_admins(context, "baka", {"avg_sold": 100}, 1))

    # Ищущему (id 1) не дублируем — ему имя уже ушло.
    assert [chat_id for chat_id, _ in fake.sent] == [2]
    assert "@baka" in fake.sent[0][1]


def test_no_admins_no_message(monkeypatch, tmp_path):
    monkeypatch.setattr(quota, "ADMINS_FILE", tmp_path / "admins.txt")
    monkeypatch.delenv("ADMIN_IDS", raising=False)

    fake = _Bot()
    asyncio.run(bot._notify_admins(SimpleNamespace(bot=fake), "baka", None, 1))

    assert fake.sent == []


def test_admin_without_chat_is_skipped(monkeypatch, tmp_path):
    """Админ не начинал чат с ботом — уведомление не роняет поиск."""
    monkeypatch.setattr(quota, "ADMINS_FILE", tmp_path / "admins.txt")
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    quota.set_admin(1)
    quota.set_admin(2)

    class _Half:
        def __init__(self) -> None:
            self.sent: list[int] = []

        async def send_message(self, chat_id: int, text: str, **kwargs) -> None:
            if chat_id == 1:
                raise RuntimeError("bot can't initiate conversation")
            self.sent.append(chat_id)

    fake = _Half()
    asyncio.run(bot._notify_admins(SimpleNamespace(bot=fake), "baka", None, 999))

    # Первый админ без чата — пропущен, второй получил.
    assert fake.sent == [2]


def test_price_is_included(monkeypatch, tmp_path):
    monkeypatch.setattr(quota, "ADMINS_FILE", tmp_path / "admins.txt")
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    quota.set_admin(1)

    fake = _Bot()
    asyncio.run(bot._notify_admins(SimpleNamespace(bot=fake), "baka", {"avg_sold": 6017}, 999))

    assert "6 017" in fake.sent[0][1]