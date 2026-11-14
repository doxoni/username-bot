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

# Пауза между запросами к Telegram, секунды. Защищает от лимита запросов.
CHECK_DELAY = 0.2

# Сколько имён проверять параллельно. Telegram жёстко лимитирует запросы:
# при 3 потоках без пауз легко словить бан на часы. Держим 1 поток.
CHECK_WORKERS = 1

# Если Telegram просит подождать дольше этого (секунды) — это не пауза,
# а бан. Ждать его в тишине нельзя: бот «засыпал» бы на сутки.
MAX_WAIT = 60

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