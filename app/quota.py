# -*- coding: utf-8 -*-
"""Квоты на свободные юзернеймы.

Сколько имён может получить каждый пользователь, задаёт админ:

    /ad 123456789 50      — выдать квоту 50 имён
    /ad                   — подсказка
    /ad list              — список выданных квот

Без выданной квоты поиск не запускается. Каждое отправленное пользователю
имя списывает одну единицу. Счётчик лежит в файле quota.db рядом с ботом.

Админы — в файле admins.txt (по одному id в строке) или в переменной
окружения ADMIN_IDS через запятую.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from app.config import ROOT_DIR

# Файл со счётчиками квот.
DB_PATH = ROOT_DIR / "quota.db"

# Файл со списком админов (по одному id в строке, # — комментарий).
ADMINS_FILE = ROOT_DIR / "admins.txt"

# Один запрос к базе за раз: sqlite3 не потокобезопасен между потоками.
_lock = threading.Lock()


@contextmanager
def _connect():
    """Соединение с базой квот (короткое, с блокировкой)."""
    with _lock:
        connection = sqlite3.connect(DB_PATH, timeout=10)
        connection.row_factory = sqlite3.Row
        try:
            yield connection
            connection.commit()
        finally:
            connection.close()


def init_db() -> None:
    """Создать таблицы квот и истории найденных имён."""
    with _connect() as connection:
        connection.execute(
            """CREATE TABLE IF NOT EXISTS quota (
                user_id     INTEGER PRIMARY KEY,
                limit_count INTEGER NOT NULL DEFAULT 0,
                used        INTEGER NOT NULL DEFAULT 0
            )"""
        )
        # Имена, которые бот уже выдавал: повторно их не предлагаем.
        # Имя уникально — его получил только один человек.
        connection.execute(
            """CREATE TABLE IF NOT EXISTS found (
                name       TEXT PRIMARY KEY,
                user_id    INTEGER NOT NULL,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )"""
        )


# ---------- Квоты ----------

def get(user_id: int) -> tuple[int, int] | None:
    """Вернуть (лимит, израсходовано) или None, если квоты не выдавали."""
    with _connect() as connection:
        row = connection.execute(
            "SELECT limit_count, used FROM quota WHERE user_id = ?", (user_id,)
        ).fetchone()
    if row is None:
        return None
    return row["limit_count"], row["used"]


def remaining(user_id: int) -> int:
    """Сколько имён пользователь ещё может получить (0 — квота не выдана)."""
    row = get(user_id)
    if row is None:
        return 0
    return max(0, row[0] - row[1])


def set_limit(user_id: int, count: int) -> int:
    """Установить квоту пользователю и вернуть её."""
    count = max(0, int(count))
    with _connect() as connection:
        connection.execute(
            """INSERT INTO quota (user_id, limit_count, used) VALUES (?, ?, 0)
               ON CONFLICT(user_id) DO UPDATE SET limit_count = excluded.limit_count""",
            (user_id, count),
        )
    return count


def add_limit(user_id: int, count: int) -> int:
    """Увеличить квоту пользователю и вернуть новый лимит."""
    count = max(0, int(count))
    with _connect() as connection:
        connection.execute(
            """INSERT INTO quota (user_id, limit_count, used) VALUES (?, ?, 0)
               ON CONFLICT(user_id) DO UPDATE SET limit_count = limit_count + excluded.limit_count""",
            (user_id, count),
        )
    row = get(user_id)
    return row[0] if row else count


def take(user_id: int, amount: int = 1) -> int:
    """Списать имена из квоты. Вернуть 1, если хватило, иначе 0.

    Проверка и списание идут одним запросом: два поиска, запущенных разом,
    не могут уйти в минус.
    """
    amount = max(1, int(amount))
    with _connect() as connection:
        cursor = connection.execute(
            """UPDATE quota SET used = used + ?
               WHERE user_id = ? AND used + ? <= limit_count""",
            (amount, user_id, amount),
        )
        return cursor.rowcount


def reset_used(user_id: int | None = None) -> int:
    """Обнулить счётчик израсходованных имён.

    :param user_id: чей счётчик сбросить; None — у всех.
    :return: сколько строк изменилось.
    """
    with _connect() as connection:
        if user_id is None:
            cursor = connection.execute("UPDATE quota SET used = 0 WHERE used <> 0")
        else:
            cursor = connection.execute(
                "UPDATE quota SET used = 0 WHERE user_id = ? AND used <> 0", (user_id,)
            )
        return cursor.rowcount


def list_all() -> list[tuple[int, int, int]]:
    """Список (user_id, лимит, израсходовано) по всем квотам."""
    with _connect() as connection:
        rows = connection.execute(
            "SELECT user_id, limit_count, used FROM quota ORDER BY user_id"
        ).fetchall()
    return [(row["user_id"], row["limit_count"], row["used"]) for row in rows]


# ---------- История найденных имён ----------

def remember(name: str, user_id: int) -> None:
    """Запомнить выданное имя, чтобы не предлагать его снова."""
    with _connect() as connection:
        connection.execute(
            "INSERT OR IGNORE INTO found (name, user_id) VALUES (?, ?)",
            (name, int(user_id)),
        )


def found_names() -> set[str]:
    """Все имена, которые бот уже выдавал."""
    with _connect() as connection:
        rows = connection.execute("SELECT name FROM found").fetchall()
    return {row["name"] for row in rows}


def forget_found() -> int:
    """Забыть всю историю выданных имён (можно предлагать снова)."""
    with _connect() as connection:
        cursor = connection.execute("DELETE FROM found")
        return cursor.rowcount


# ---------- Админы ----------

def read_admin_ids() -> list[int]:
    """Список id админов из admins.txt и переменной ADMIN_IDS."""
    ids: set[int] = set()

    env = os.environ.get("ADMIN_IDS", "")
    for part in env.replace(";", ",").split(","):
        part = part.strip()
        if part.isdigit():
            ids.add(int(part))

    if ADMINS_FILE.exists():
        try:
            lines = ADMINS_FILE.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        for line in lines:
            line = line.split("#", 1)[0].strip()
            if line.isdigit():
                ids.add(int(line))
    return sorted(ids)


def is_admin(user_id: int) -> bool:
    """Админ ли пользователь."""
    return int(user_id) in read_admin_ids()


def set_admin(user_id: int, admin: bool = True) -> bool:
    """Добавить или убрать админа в admins.txt.

    :return: True, если список изменился.
    """
    ids = set(read_admin_ids())
    if admin:
        if int(user_id) in ids:
            return False
        ids.add(int(user_id))
    else:
        if int(user_id) not in ids:
            return False
        ids.discard(int(user_id))

    ADMINS_FILE.write_text(
        "\n".join(str(value) for value in sorted(ids)) + "\n", encoding="utf-8"
    )
    return True