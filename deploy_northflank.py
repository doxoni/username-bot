# -*- coding: utf-8 -*-
"""Развернуть username-bot на Northflank через API.

Запуск: python deploy_northflank.py

Ключ API Northflank: переменная окружения NORTHFLANK_API_KEY или файл
northflank_key.txt в корне проекта (файл не коммитится).
Токен бота: переменная TELEGRAM_TOKEN или файл token.txt.

Скрипт создаёт проект (если его ещё нет) и сервис, который собирается из
Dockerfile по коммитам ветки main. Секреты бота уходят в переменные окружения
сервиса, а не в образ. Сервер ставим во Франкфурт — ближайший к Украине.
"""

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

API_BASE = "https://api.northflank.com/v1"
ROOT = Path(__file__).resolve().parent

PROJECT_NAME = "username-bot"
SERVICE_NAME = "username-bot"
REGION = "europe-west-frankfurt"  # Франкфурт — ближайший к Украине
REPO_URL = "https://github.com/doxoni/username-bot"
BRANCH = "main"


# ---------- Секреты ----------
def load_secret(env_name: str, file_name: str) -> str:
    """Секрет из окружения или из файла рядом с проектом."""
    value = os.environ.get(env_name, "").strip()
    if value:
        return value
    path = ROOT / file_name
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    return ""


def load_admins() -> str:
    """id админов из admins.txt строкой через запятую (для ADMIN_IDS)."""
    path = ROOT / "admins.txt"
    if not path.exists():
        return ""
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.isdigit():
            ids.append(line)
    return ",".join(ids)


class Api:
    """Тонкий клиент Northflank API."""

    def __init__(self, token: str) -> None:
        self.token = token

    def call(self, method: str, path: str, payload: dict | None = None):
        """Запрос. Возвращает (статус, тело). Тело — dict или текст ошибки."""
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            API_BASE + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read().decode("utf-8", "replace")
                return response.status, (json.loads(body) if body else {})
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")


def _show(step: str, status: int, body) -> None:
    """Напечатать результат шага (секреты не печатаем)."""
    if isinstance(body, (dict, list)):
        text = json.dumps(body, ensure_ascii=False)[:600]
    else:
        text = str(body)[:600]
    print(f"[{status}] {step}: {text}")


def find_project(api: Api, name: str) -> str | None:
    """Найти проект по имени (id или None)."""
    status, body = api.call("GET", "/v1/projects")
    if status != 200 or not isinstance(body, list):
        _show("Список проектов", status, body)
        return None
    for project in body:
        if project.get("name") == name:
            return project.get("id")
    return None


def create_project(api: Api, name: str) -> str | None:
    """Создать проект в европейском регионе."""
    status, body = api.call(
        "POST", "/v1/projects", {"name": name, "region": REGION}
    )
    _show("Создание проекта", status, body)
    if status in (200, 201) and isinstance(body, dict):
        return body.get("id")
    return None


def service_payload(token: str, api_id: str, api_hash: str, admins: str) -> dict:
    """Описание сервиса: сборка из Dockerfile, переменные окружения."""
    variables: dict[str, dict] = {
        "TELEGRAM_TOKEN": {"value": token},
        "TELETHON_API_ID": {"value": api_id},
        "TELETHON_API_HASH": {"value": api_hash},
    }
    # Админов на хосте иначе не будет: admins.txt в Git не попадает.
    if admins:
        variables["ADMIN_IDS"] = {"value": admins}
    return {
        "name": SERVICE_NAME,
        "serviceType": "combined",
        "deployment": {
            "build": {
                "buildType": "dockerfile",
                "dockerfile": {"path": "Dockerfile"},
                "repository": {"url": REPO_URL, "branch": BRANCH},
            }
        },
        "runtimeEnvironment": {"variables": variables},
    }


def main() -> None:
    """Создать проект и сервис, задеплоить."""
    token = load_secret("NORTHFLANK_API_KEY", "northflank_key.txt")
    if not token:
        print(
            "Нет ключа Northflank. Положи его в northflank_key.txt "
            "или задай переменную NORTHFLANK_API_KEY."
        )
        return

    bot_token = load_secret("TELEGRAM_TOKEN", "token.txt")
    if not bot_token:
        print("Нет токена бота (token.txt или TELEGRAM_TOKEN).")
        return

    keys = load_secret("TELETHON_API_ID", "mtproto_keys.txt")
    api_id = api_hash = ""
    if keys:
        lines = [line.strip() for line in keys.splitlines() if line.strip()]
        if len(lines) >= 2:
            api_id, api_hash = lines[0], lines[1]

    api = Api(token)

    project_id = find_project(api, PROJECT_NAME)
    if not project_id:
        project_id = create_project(api, PROJECT_NAME)
    if not project_id:
        print("Не создал проект.")
        return
    print(f"Проект {PROJECT_NAME}: {project_id}")

    status, body = api.call(
        "POST",
        f"/v1/projects/{project_id}/services",
        service_payload(bot_token, api_id, api_hash, load_admins()),
    )
    _show("Создание сервиса", status, body)


if __name__ == "__main__":
    main()