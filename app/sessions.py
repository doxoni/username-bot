# -*- coding: utf-8 -*-
"""Список аккаунтов для точной проверки юзернеймов.

Сессии лежат в папке sessions/ — по файлу на аккаунт:
  272596087_telethon.session — сессия Telethon (файл SQLite);
  272596087.json — ключи аккаунта (app_id, app_hash), если есть.

Каждый аккаунт проверяет имена методом account.checkUsername. Лимит Telegram
считается на аккаунт, а не на бота: чем больше сессий, тем реже проверки
придерживают и тем больше имён успевает проверить бот.

Если папки sessions/ нет или в ней нет сессий, используется старая схема —
сессия mtproto_session.session в корне проекта. Если папка есть, старая сессия
всё равно подключается: это такой же аккаунт, просто он лежит не в папке.

Запуск: ничего запускать не нужно, бот читает папку при старте.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from app.config import ROOT_DIR

# Папка с сессиями.
SESSION_DIR = ROOT_DIR / "sessions"

# Файл с ключами, если переменные окружения не заданы.
KEYS_FILE = ROOT_DIR / "mtproto_keys.txt"

# Сессия «одним файлом», как было до папки sessions/.
LEGACY_SESSION = ROOT_DIR / "mtproto_session"


@dataclass(frozen=True)
class Account:
    """Один аккаунт: файл сессии и ключи приложения."""

    # Путь без расширения — именно в таком виде его ждёт Telethon.
    session_path: Path
    api_id: int
    api_hash: str
    # Метка для логов: имя файла, без личных данных.
    title: str


def _load_keys() -> tuple[int, str] | None:
    """Ключи приложения из окружения или mtproto_keys.txt (None, если их нет)."""
    try:
        # Импорт внутри функции: telethon может быть не установлен,
        # а список аккаунтов нужен и без него.
        from app.mtproto_check import _load_keys as load

        return load()
    except Exception:
        return None


def _keys_from_json(path: Path) -> tuple[int, str] | None:
    """Достать app_id и app_hash из json рядом с сессией."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    api_id = data.get("app_id") or data.get("api_id") or data.get("id")
    api_hash = data.get("app_hash") or data.get("api_hash") or data.get("hash")
    if api_id is None or not api_hash:
        return None
    try:
        return int(api_id), str(api_hash)
    except (TypeError, ValueError):
        return None


def _find_json(stem: Path) -> Path | None:
    """Найти json с ключами для сессии.

    Имя json может не совпадать с именем сессии: рядом с
    «272596087_telethon.session» лежит «272596087.json».
    """
    direct = stem.with_suffix(".json")
    if direct.exists():
        return direct

    name = stem.name
    for suffix in ("_telethon", "_session", "-telethon"):
        if name.endswith(suffix):
            candidate = stem.with_name(name[: -len(suffix)]).with_suffix(".json")
            if candidate.exists():
                return candidate

    # Другой вариант: json, чьё имя — начало имени сессии.
    for candidate in sorted(stem.parent.glob("*.json")):
        if name.startswith(candidate.stem):
            return candidate
    return None


def _account_for(session_file: Path) -> Account | None:
    """Собрать аккаунт по файлу сессии (None — ключей не нашлось)."""
    stem = session_file.with_suffix("")
    json_file = _find_json(stem)

    keys = _keys_from_json(json_file) if json_file is not None else None
    if keys is None:
        keys = _load_keys()
    if keys is None:
        return None

    title = json_file.stem if json_file is not None else stem.name
    return Account(stem, keys[0], keys[1], title)


def _legacy_accounts() -> list[Account]:
    """Старая сессия одним файлом (если папки sessions/ нет)."""
    session_file = LEGACY_SESSION.with_suffix(".session")
    if not session_file.exists():
        return []
    account = _account_for(session_file)
    return [account] if account is not None else []


def list_accounts(session_dir: Path | None = None) -> list[Account]:
    """Вернуть все аккаунты, чьи сессии лежат в папке sessions/.

    Старая сессия mtproto_session.session в корне проекта тоже
    подключается, если её ещё не перенесли в sessions/.

    :param session_dir: папка с сессиями (по умолчанию — sessions/ в корне).
    """
    directory = session_dir or SESSION_DIR
    if not directory.exists():
        return _legacy_accounts()

    accounts: list[Account] = []
    for session_file in sorted(directory.glob("*.session")):
        account = _account_for(session_file)
        if account is not None:
            accounts.append(account)

    # Папка есть, но сессий в ней нет — работаем по-старому.
    if not accounts:
        return _legacy_accounts()

    # Старая сессия из корня — это ещё один аккаунт. Берём её, только если
    # такого файла нет в папке: иначе один аккаунт подключился бы дважды.
    in_dir = {path.stem for path in directory.glob("*.session")}
    for account in _legacy_accounts():
        if account.session_path.name not in in_dir:
            accounts.append(account)
    return accounts


# ---------- Приём сессии файлом из чата ----------
def session_file_name(file_name: str) -> str:
    """Привести имя присланного файла к безопасному «*.session»."""
    name = Path(file_name or "session").name
    if not name.lower().endswith(".session"):
        name += ".session"
    return name


def json_file_name(file_name: str) -> str:
    """Привести имя присланного файла ключей к безопасному «*.json»."""
    name = Path(file_name or "keys").name
    if not name.lower().endswith(".json"):
        name += ".json"
    return name


def save_session(file_name: str, data: bytes) -> Path:
    """Сохранить присланный файл сессии в sessions/ и вернуть путь."""
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSION_DIR / session_file_name(file_name)
    path.write_bytes(data)
    return path


def save_json(file_name: str, data: bytes) -> Path:
    """Сохранить присланный файл ключей в sessions/ и вернуть путь."""
    SESSION_DIR.mkdir(parents=True, exist_ok=True)
    path = SESSION_DIR / json_file_name(file_name)
    path.write_bytes(data)
    return path


def find_session_for_json(json_path: Path) -> Path | None:
    """Найти файл сессии для присланного json (по имени).

    «272596087.json» -> «272596087.session» или «272596087_telethon.session».
    """
    exact = json_path.with_suffix(".session")
    if exact.exists():
        return exact
    stem = json_path.stem
    for candidate in sorted(json_path.parent.glob(f"{stem}*.session")):
        return candidate
    return None


def account_from_file(session_path: Path) -> Account | None:
    """Собрать аккаунт по файлу сессии (None — ключей не нашлось)."""
    return _account_for(session_path)