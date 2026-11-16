# -*- coding: utf-8 -*-
"""Мини-сервер для проверки живости.

Хостингу (Hugging Face Spaces) нужно, чтобы контейнер слушал порт: если
порта нет, площадка считает сервис упавшим и показывает ошибку. Боту этот
сервер не нужен — он отвечает «ok» на любой адрес и не мешает long polling.

Запуск: бот поднимает сервер сам, если в окружении есть SPACE_ID (площадка
выставляет его сама). Отдельно запускать не нужно.
"""

from __future__ import annotations

import logging
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import threading

logger = logging.getLogger("username-bot.health")


class _Server(ThreadingHTTPServer):
    """Порт держим жёстко: повторный bind на него должен падать.

    Без этого на Windows второй сервер садится на тот же порт, и проверка
    «порт занят» перестаёт работать.
    """

    allow_reuse_address = False


class _Handler(BaseHTTPRequestHandler):
    """Отвечает «ok» на любой GET-запрос."""

    def do_GET(self) -> None:  # noqa: N802 (имя задано стандартной библиотекой)
        body = b"ok"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        """Не засорять консоль запросами проверки живости."""
        return


def start(port: int = 7860) -> ThreadingHTTPServer | None:
    """Поднять сервер живости в отдельном потоке.

    :param port: порт (0 — любой свободный, нужен для тестов).
    :return: запущенный сервер или None, если порт занять не удалось.
    """
    try:
        server = _Server(("0.0.0.0", port), _Handler)
    except OSError as exc:
        logger.warning("Не занял порт %d (%s)", port, type(exc).__name__)
        return None

    thread = threading.Thread(
        target=server.serve_forever, daemon=True, name="health"
    )
    thread.start()
    logger.info("Сервер живости слушает порт %d", server.server_address[1])
    return server