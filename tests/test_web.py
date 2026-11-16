# -*- coding: utf-8 -*-
"""Веб-приёмник: проверка живости и вебхук Telegram.

Запуск: python -m pytest tests/ -q
"""

import asyncio

from app.web import create_app


class _Loop:
    """Цикл-заглушка: выполняет переданное сразу, без потоков."""

    def call_soon_threadsafe(self, callback, *args):
        callback(*args)


class _Bot:
    """Бот-заглушка: Update.de_json требует какой-то объект."""


class _App:
    """Часть Application, нужная веб-приёмнику."""

    def __init__(self) -> None:
        self.bot = _Bot()
        self.update_queue = asyncio.Queue()


def _client(monkeypatch, secret: str = ""):
    """Готовый тестовый клиент и его приложение."""
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", secret)
    application = _App()
    app = create_app(application, _Loop())
    return app.test_client(), application


def test_health_answers_ok(monkeypatch):
    """Проверка живости отвечает 200."""
    client, _ = _client(monkeypatch)
    response = client.get("/api/health")

    assert response.status_code == 200
    assert response.data == b"ok"


def test_webhook_puts_update_in_queue(monkeypatch):
    """Обновление с верным секретом уходит в очередь бота."""
    client, application = _client(monkeypatch, secret="s3cret")
    response = client.post(
        "/telegram/webhook",
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": "s3cret"},
    )

    assert response.status_code == 200
    assert not application.update_queue.empty()


def test_webhook_rejects_wrong_secret(monkeypatch):
    """Чужой запрос отбивается 403 и в очередь не попадает."""
    client, application = _client(monkeypatch, secret="s3cret")
    response = client.post(
        "/telegram/webhook",
        json={"update_id": 1},
        headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
    )

    assert response.status_code == 403
    assert application.update_queue.empty()


def test_webhook_rejects_garbage(monkeypatch):
    """Вместо JSON — 400, а не падение."""
    client, _ = _client(monkeypatch)
    response = client.post(
        "/telegram/webhook", data="не json", content_type="text/plain"
    )

    assert response.status_code == 400


def test_webhook_accepts_without_secret_when_not_set(monkeypatch):
    """Если секрет не задан — запросы принимаются (проверка выключена)."""
    client, application = _client(monkeypatch, secret="")
    response = client.post("/telegram/webhook", json={"update_id": 2})

    assert response.status_code == 200
    assert not application.update_queue.empty()