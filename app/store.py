# -*- coding: utf-8 -*-
"""Облачное хранилище сессий аккаунтов.

Зачем: у бесплатного контейнера Render нет постоянного диска, и папка
sessions/ пропадает при каждой пересборке. Приватный Gist переживает деплой:
бот при старте скачивает сессии оттуда, а присланный в чат файл сразу
складывает обратно.

Настройки — переменные окружения:
  GITHUB_TOKEN — токен GitHub с правом gist (секрет, в Git не хранится);
  GIST_ID      — id приватного гиста с сессиями.

Без них хранилище просто выключено, и бот работает как раньше — только с
локальной папкой sessions/.

Запуск: отдельно не запускается, бот вызывает сам.
"""

from __future__ import annotations

import base64
import json
import logging
import os
import urllib.error
import urllib.request
from pathlib import Path

from app.sessions import SESSION_DIR

logger = logging.getLogger("username-bot.store")

API = "https://api.github.com"


# ---------- Настройки ----------
def _token() -> str:
    """Токен GitHub из окружения."""
    return os.environ.get("GITHUB_TOKEN", "").strip()


def _gist_id() -> str:
    """id гиста с сессиями."""
    return os.environ.get("GIST_ID", "").strip()


def enabled() -> bool:
    """Хранилище настроено (есть токен и id гиста)."""
    return bool(_token() and _gist_id())


def _call(method: str, path: str, payload: dict | None = None):
    """Запрос к GitHub API. Возвращает (статус, тело)."""
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    request = urllib.request.Request(
        API + path,
        data=data,
        method=method,
        headers={
            "Authorization": f"Bearer {_token()}",
            "Accept": "application/vnd.github+json",
            "Content-Type": "application/json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.status, json.load(response)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8", "replace")


# ---------- Обмен с облаком ----------
def restore_sessions() -> int:
    """Скачать сессии из облака в sessions/.

    :return: сколько файлов скачано.
    """
    if not enabled():
        return 0

    status, body = _call("GET", f"/gists/{_gist_id()}")
    if status != 200 or not isinstance(body, dict):
        logger.warning("Облако сессий недоступно (%s)", status)
        return 0

    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    restored = 0
    for name, info in (body.get("files") or {}).items():
        # В облаке лежат и сессии (.session), и ключи аккаунтов (.json).
        if not (name.endswith(".session") or name.endswith(".json")):
            continue
        try:
            data = base64.b64decode(info.get("content", ""))
        except (ValueError, TypeError):
            logger.warning("Файл %s в облаке повреждён — пропускаю", name)
            continue
        (SESSION_DIR / name).write_bytes(data)
        restored += 1

    if restored:
        logger.info("Сессий из облака: %d", restored)
    return restored


def backup_session(path: Path) -> bool:
    """Положить файл сессии в облако (добавить или заменить).

    :return: True, если облако приняло файл.
    """
    if not enabled():
        return False

    try:
        content = base64.b64encode(path.read_bytes()).decode("ascii")
        status, _ = _call(
            "PATCH", f"/gists/{_gist_id()}", {"files": {path.name: {"content": content}}}
        )
    except OSError as exc:
        logger.warning("Не сохранил сессию в облако: %s", exc)
        return False

    if status != 200:
        logger.warning("Облако сессий не приняло файл (%s)", status)
        return False
    return True