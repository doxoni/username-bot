# -*- coding: utf-8 -*-
"""Развернуть username-bot на Render (бесплатный тариф, режим webhook).

Запуск: python deploy_render.py

Ключ Render: переменная RENDER_API_KEY или файл render_key.txt (не в Git).
Токен бота: token.txt или переменная TELEGRAM_TOKEN.
Ключи Telethon: mtproto_keys.txt (api_id и app_hash первыми двумя строками).
Админы: admins.txt (по id в строке).

Почему webhook: на бесплатном тарифе контейнер засыпает без входящих
запросов. Бот в режиме webhook спит вместе с ним и просыпается от сообщения
в Telegram — так часы тратятся только на реальную работу.
"""

import json
import os
import secrets
import sys
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

API = "https://api.render.com/v1"
ROOT = Path(__file__).resolve().parent

SERVICE_NAME = "username-bot"
REPO = "https://github.com/doxoni/username-bot"
BRANCH = "main"
REGION = "frankfurt"

# Секрет вебхука хранится здесь, чтобы не менять его при каждом деплое.
ENV_FILE = ROOT / "render_env.txt"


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


def _load_saved() -> dict:
    """Сохранённые настройки деплоя (секрет вебхука и адрес)."""
    if not ENV_FILE.exists():
        return {}
    saved: dict[str, str] = {}
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            key, _, value = line.partition("=")
            saved[key.strip()] = value.strip()
    return saved


def _save(saved: dict) -> None:
    """Записать настройки деплоя обратно."""
    lines = [f"{key}={value}" for key, value in saved.items()]
    ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")


class Api:
    """Тонкий клиент Render API."""

    def __init__(self, token: str) -> None:
        self.token = token

    def call(self, method: str, path: str, payload=None):
        """Запрос. Возвращает (статус, тело) — тело словарь или текст."""
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = urllib.request.Request(
            API + path,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                body = response.read().decode("utf-8", "replace")
                return response.status, (json.loads(body) if body else {})
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")


# ---------- Шаги ----------
def find_service(api: Api, name: str) -> str | None:
    """Найти сервис по имени (id или None)."""
    status, body = api.call("GET", "/services")
    if status != 200 or not isinstance(body, list):
        print(f"Список сервисов недоступен [{status}]: {str(body)[:200]}")
        return None
    for item in body:
        service = item.get("service") or item
        if service.get("name") == name:
            return service.get("id")
    return None


def find_owner(api: Api) -> str | None:
    """id владельца аккаунта: Render требует его при создании сервиса."""
    status, body = api.call("GET", "/owners")
    if status != 200 or not isinstance(body, list) or not body:
        print(f"Список владельцев недоступен [{status}]: {str(body)[:200]}")
        return None
    first = body[0] or {}
    owner = first.get("owner") or first
    return owner.get("id")


def create_service(api: Api) -> str | None:
    """Создать веб-сервис из GitHub-репозитория (Docker, бесплатный план)."""
    owner_id = find_owner(api)
    if not owner_id:
        print("Не узнал id владельца аккаунта Render.")
        return None

    payload = {
        "type": "web_service",
        "name": SERVICE_NAME,
        "ownerId": owner_id,
        "repo": REPO,
        "branch": BRANCH,
        "autoDeploy": "yes",
        "serviceDetails": {
            "env": "docker",
            "plan": "free",
            # Регион Render ждёт здесь, а не на верхнем уровне: иначе молча
            # ставит oregon (США) вместо Франкфурта.
            "region": REGION,
            "healthCheckPath": "/api/health",
        },
    }
    status, body = api.call("POST", "/services", payload)
    if status in (200, 201) and isinstance(body, dict):
        service_id = (body.get("service") or {}).get("id")
        print(f"Сервис создан: {service_id}")
        return service_id
    print(f"Не создал сервис [{status}]: {str(body)[:300]}")
    return None


def service_url(api: Api, service_id: str) -> str:
    """Адрес сервиса (Render выдаёт его после создания)."""
    status, body = api.call("GET", f"/services/{service_id}")
    if status != 200 or not isinstance(body, dict):
        return ""
    # GET /services/{id} отдаёт сам сервис без обёртки «service».
    details = body.get("serviceDetails") or {}
    return details.get("url", "")


def set_env_vars(api: Api, service_id: str, variables: dict[str, str]) -> bool:
    """Задать переменные окружения сервиса."""
    payload = [{"key": key, "value": value} for key, value in variables.items()]
    status, body = api.call("PUT", f"/services/{service_id}/env-vars", payload)
    if status in (200, 201):
        print(f"Переменных задано: {len(payload)}")
        return True
    print(f"Не задал переменные [{status}]: {str(body)[:300]}")
    return False


def collect_secrets(webhook_url: str, webhook_secret: str, gist_id: str) -> dict[str, str]:
    """Собрать переменные окружения для сервиса."""
    variables = {
        "TELEGRAM_MODE": "webhook",
        "TELEGRAM_WEBHOOK_URL": webhook_url,
        "TELEGRAM_WEBHOOK_SECRET": webhook_secret,
        "APP_URL": webhook_url[: -len("/telegram/webhook")],
    }

    # Облачное хранилище сессий: приватный Gist переживает пересборку
    # контейнера, а токен нужен боту, чтобы писать туда файлы.
    github_token = load_secret("GITHUB_TOKEN", "github_token.txt")
    if github_token:
        variables["GITHUB_TOKEN"] = github_token
    if gist_id:
        variables["GIST_ID"] = gist_id

    token = load_secret("TELEGRAM_TOKEN", "token.txt")
    if token:
        variables["TELEGRAM_TOKEN"] = token

    admins = _admin_ids()
    if admins:
        variables["ADMIN_IDS"] = admins

    keys = load_secret("TELETHON_API_ID", "mtproto_keys.txt")
    if keys:
        lines = [line.strip() for line in keys.splitlines() if line.strip()]
        if len(lines) >= 2:
            variables["TELETHON_API_ID"] = lines[0]
            variables["TELETHON_API_HASH"] = lines[1]
    return variables


def _admin_ids() -> str:
    """id админов из admins.txt строкой через запятую."""
    path = ROOT / "admins.txt"
    if not path.exists():
        return ""
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line.isdigit():
            ids.append(line)
    return ",".join(ids)


def main() -> None:
    """Создать сервис, задать переменные и задеплоить."""
    token = load_secret("RENDER_API_KEY", "render_key.txt")
    if not token:
        print("Нет ключа Render. Положи его в render_key.txt или задай RENDER_API_KEY.")
        return

    api = Api(token)

    service_id = find_service(api, SERVICE_NAME)
    if not service_id:
        service_id = create_service(api)
    if not service_id:
        print("Сервис не создан.")
        return

    url = service_url(api, service_id)
    if not url:
        print("Не узнал адрес сервиса.")
        return

    webhook_url = url.rstrip("/") + "/telegram/webhook"

    saved = _load_saved()
    webhook_secret = saved.get("TELEGRAM_WEBHOOK_SECRET") or secrets.token_urlsafe(32)
    gist_id = saved.get("GIST_ID", "").strip() or os.environ.get("GIST_ID", "").strip()

    if not set_env_vars(api, service_id, collect_secrets(webhook_url, webhook_secret, gist_id)):
        return

    saved["TELEGRAM_WEBHOOK_SECRET"] = webhook_secret
    if gist_id:
        saved["GIST_ID"] = gist_id
    _save(saved)

    print(f"Готово. Адрес бота: {url}")
    print(f"Вебхук: {webhook_url}")
    print("Секрет вебхука сохранён в render_env.txt")
    if gist_id:
        print(f"Облако сессий: GIST_ID {gist_id}")
    else:
        print("Облако сессий не настроено: нет GIST_ID")
    print("Деплой запускается автоматически — проверь логи на Render.")


if __name__ == "__main__":
    main()