# -*- coding: utf-8 -*-
"""Развернуть username-bot на Hugging Face Spaces.

Запуск: python deploy_hf.py

Ключ HF: переменная HF_TOKEN или файл hf_key.txt (не коммитится).
Токен бота: token.txt или переменная TELEGRAM_TOKEN.
Ключи Telethon: mtproto_keys.txt (первые две строки — api_id и app_hash).
Админы: admins.txt (по id в строке).

Скрипт создаёт приватный Space с Docker-сборкой, кладёт секреты бота в
настройки Space (в образ они не попадают) и заливает код. После сборки
площадка сама поднимает контейнер — бот стартует в long polling.
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

API = "https://huggingface.co"
ROOT = Path(__file__).resolve().parent

SPACE_NAME = "username-bot"
# Сколько ждать сборки контейнера на площадке.
BUILD_WAIT_SECONDS = 600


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


def _redact(text: str, secret: str) -> str:
    """Спрятать токен, если git всё-таки напечатал его в ошибке."""
    if secret:
        return text.replace(secret, "***")
    return text


class Hub:
    """Тонкий клиент Hugging Face API."""

    def __init__(self, token: str) -> None:
        self.token = token

    def call(self, method: str, path: str, payload: dict | None = None):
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
            with urllib.request.urlopen(request, timeout=60) as response:
                body = response.read().decode("utf-8", "replace")
                return response.status, (json.loads(body) if body else {})
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read().decode("utf-8", "replace")


# ---------- Шаги ----------
def whoami(hub: Hub) -> str | None:
    """Имя пользователя по ключу."""
    status, body = hub.call("GET", "/api/whoami-v2")
    if status != 200 or not isinstance(body, dict):
        print(f"Ключ не подошёл [{status}]: {str(body)[:200]}")
        return None
    return body.get("name")


def create_space(hub: Hub, owner: str, name: str) -> bool:
    """Создать Space с Docker-сборкой (приватный, если площадка позволяет)."""
    for private in (True, False):
        status, body = hub.call(
            "POST",
            "/api/repos/create",
            {"type": "space", "name": name, "sdk": "docker", "private": private},
        )
        if status in (200, 201):
            kind = "приватный" if private else "публичный"
            print(f"Space создан ({kind}): {owner}/{name}")
            return True
        print(f"Не создал Space [{status}]: {str(body)[:200]}")
    return False


def set_secrets(hub: Hub, repo_id: str, secrets: dict[str, str]) -> None:
    """Положить секреты в настройки Space (ключи печатаем, значения — нет)."""
    for key, value in secrets.items():
        if not value:
            print(f"  {key} — пусто, пропускаю")
            continue
        status, body = hub.call(
            "POST", f"/api/spaces/{repo_id}/secrets", {"key": key, "data": value}
        )
        if status in (200, 201):
            print(f"  {key} — задан")
        else:
            print(f"  {key} — не задался [{status}]: {str(body)[:200]}")


def collect_secrets() -> dict[str, str]:
    """Собрать секреты бота из локальных файлов и окружения."""
    secrets = {
        "TELEGRAM_TOKEN": load_secret("TELEGRAM_TOKEN", "token.txt"),
        "ADMIN_IDS": _admin_ids(),
    }

    keys = load_secret("TELETHON_API_ID", "mtproto_keys.txt")
    if keys:
        lines = [line.strip() for line in keys.splitlines() if line.strip()]
        if len(lines) >= 2:
            secrets["TELETHON_API_ID"] = lines[0]
            secrets["TELETHON_API_HASH"] = lines[1]
    return secrets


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


def push_code(token: str, repo_id: str) -> bool:
    """Залить код в репозиторий Space (git push по токену)."""
    auth_url = f"https://user:{token}@huggingface.co/spaces/{repo_id}"
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    try:
        result = subprocess.run(
            ["git", "push", auth_url, "main:main"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=env,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        print("git push не уложился в 5 минут.")
        return False

    output = _redact((result.stdout or "") + (result.stderr or ""), token)
    print(output.strip()[-500:])
    return result.returncode == 0


def wait_running(hub: Hub, repo_id: str) -> None:
    """Подождать, пока контейнер соберётся и поднимется."""
    deadline = time.monotonic() + BUILD_WAIT_SECONDS
    last = ""
    while time.monotonic() < deadline:
        status, body = hub.call("GET", f"/api/spaces/{repo_id}/runtime")
        stage = body.get("stage", "?") if isinstance(body, dict) else "?"
        if stage != last:
            print(f"Сборка: {stage}")
            last = stage
        if stage == "RUNNING":
            print(f"Бот поднялся: https://{repo_id}.hf.space")
            return
        if stage in ("BUILD_ERROR", "RUNTIME_ERROR", "CONFIG_ERROR"):
            print(f"Площадка остановила сборку: {stage}")
            return
        time.sleep(10)
    print("Сборка не уложилась в 10 минут — посмотри статус в браузере.")


def main() -> None:
    """Создать Space, залить секреты и код, дождаться запуска."""
    token = load_secret("HF_TOKEN", "hf_key.txt")
    if not token:
        print("Нет ключа HF. Положи его в hf_key.txt или задай HF_TOKEN.")
        return

    hub = Hub(token)
    owner = whoami(hub)
    if not owner:
        return
    print(f"Аккаунт HF: {owner}")

    repo_id = f"{owner}/{SPACE_NAME}"
    status, _ = hub.call("GET", f"/api/spaces/{repo_id}")
    if status != 200 and not create_space(hub, owner, SPACE_NAME):
        print("Space не создан.")
        return

    set_secrets(hub, repo_id, collect_secrets())

    if not push_code(token, repo_id):
        print("Код не залит.")
        return

    wait_running(hub, repo_id)


if __name__ == "__main__":
    main()