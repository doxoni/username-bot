# -*- coding: utf-8 -*-
"""Настройки проекта.

Запуск: токен берётся из переменной окружения TELEGRAM_TOKEN,
либо из файла token.txt в корне проекта (файл не коммитится).
"""

import os
from pathlib import Path

# ---------- Параметры поиска ----------

# Сколько имён генерировать за один запрос пользователя.
BATCH_SIZE = 30

# Сколько имён проверять параллельно. t.me держит 2-3 потока без бана,
# но Bot API за такие проверки банит на сутки — его мы не используем.
CHECK_WORKERS = 2

# Пауза между запросами к t.me, секунды.
CHECK_DELAY = 0.15

# Сколько имён максимум проверить за один поиск, прежде чем сдаться.
MAX_CHECKS = 5000

# Как часто обновлять сообщение с прогрессом, секунды.
PROGRESS_EVERY = 15

# Сколько раз повторять запрос при ошибке 429 (слишком много запросов).
MAX_RETRIES = 3

# Таймаут одного запроса к Telegram, секунды.
REQUEST_TIMEOUT = 15

# Корень проекта (папка над app/).
ROOT_DIR = Path(__file__).resolve().parent.parent


def load_token() -> str:
    """Вернуть токен бота из окружения или файла token.txt."""
    token = os.environ.get("TELEGRAM_TOKEN", "").strip()
    if token:
        return token
    path = ROOT_DIR / "token.txt"
    if path.exists():
        token = path.read_text(encoding="utf-8").strip()
        if token:
            return token
    raise RuntimeError(
        "Нет токена бота. Создай файл token.txt в папке проекта "
        "или задай переменную окружения TELEGRAM_TOKEN."
    )