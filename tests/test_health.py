# -*- coding: utf-8 -*-
"""Сервер живости: отвечает «ok», чтобы хостинг видел контейнер живым.

Запуск: python -m pytest tests/ -q
"""

import urllib.request

from app.health import start


def test_health_server_answers_ok():
    """На любой адрес приходит 200 и «ok»."""
    server = start(0)
    assert server is not None

    port = server.server_address[1]
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=5) as response:
            assert response.status == 200
            assert response.read() == b"ok"
    finally:
        server.shutdown()
        server.server_close()


def test_health_server_reports_busy_port():
    """Занятый порт — не падение, а None."""
    first = start(0)
    assert first is not None
    port = first.server_address[1]
    try:
        assert start(port) is None
    finally:
        first.shutdown()
        first.server_close()