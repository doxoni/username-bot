# -*- coding: utf-8 -*-
"""Веб-приёмник для режима webhook.

Запуск: бот поднимает его сам при TELEGRAM_MODE=webhook. Отдельно запускать
не нужно.

Зачем: на бесплатном хостинге контейнер спит, пока нет входящих запросов.
Telegram присылает обновление POST-запросом — этот запрос и будит контейнер.
Поэтому бот не опрашивает Telegram сам, а ждёт вебхук.
"""

from __future__ import annotations

import logging
import os

from flask import Flask, abort, request
from telegram import Update

logger = logging.getLogger("username-bot.web")

# Заголовок с секретом: без совпадения запросы не принимаем.
SECRET_HEADER = "X-Telegram-Bot-Api-Secret-Token"


def create_app(application, loop) -> Flask:
    """Собрать Flask-приложение, складывающее апдейты в очередь бота.

    :param application: собранный Application бота.
    :param loop: цикл событий, в котором живёт бот.
    """
    app = Flask(__name__)
    secret = os.environ.get("TELEGRAM_WEBHOOK_SECRET", "")

    @app.get("/api/health")
    def health() -> str:
        """Проверка живости для хостинга."""
        return "ok"

    @app.post("/telegram/webhook")
    def webhook() -> str:
        """Принять обновление от Telegram."""
        if secret and request.headers.get(SECRET_HEADER) != secret:
            abort(403)
        data = request.get_json(force=True, silent=True)
        if not isinstance(data, dict):
            abort(400)

        update = Update.de_json(data, application.bot)
        if update is not None:
            # Очередь живёт в цикле бота — кладём потокобезопасно.
            loop.call_soon_threadsafe(application.update_queue.put_nowait, update)
        return "ok"

    return app


def serve(application, loop) -> None:
    """Поднять веб-сервер. Блокирующий вызов."""
    port = int(os.environ.get("PORT", "5055"))
    app = create_app(application, loop)
    logger.info("Веб-сервер слушает порт %d", port)
    app.run(host="0.0.0.0", port=port, use_reloader=False, threaded=True)