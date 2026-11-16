# -*- coding: utf-8 -*-
"""Конвертация tdata (Telegram Desktop) в сессию Telethon.

tdata — папка с зашифрованными ключами Telegram Desktop. Telethon её не
понимает, поэтому ключи достаёт opentele и собирает обычную сессию.

Запуск: бот вызывает сам, когда админ присылает архив или файлы tdata.
"""

from __future__ import annotations

import logging
import zipfile
from pathlib import Path

logger = logging.getLogger("username-bot.tdata")

# По этим файлам узнаём папку tdata.
TData_MARKS = ("key_datas", "key_data", "D877F783D5D3EF8C")

# Файлы Telegram Desktop, которые пользователь может прислать по одному.
TData_FILE_MARKS = (
    "key_data",
    "d877f783d5d3ef8c",
    "settings0s",
    "settings1s",
    "user_data",
    "emoji",
)


def looks_like_tdata(file_name: str) -> bool:
    """Имя файла похоже на файл из папки tdata."""
    base = (file_name or "").rsplit("/", 1)[-1].lower()
    return base.startswith(TData_FILE_MARKS)


def find_tdata_dir(root: Path) -> Path | None:
    """Найти папку tdata среди распакованных файлов."""
    if any((root / mark).exists() for mark in TData_MARKS):
        return root
    for candidate in root.rglob("*"):
        if candidate.is_dir() and any((candidate / mark).exists() for mark in TData_MARKS):
            return candidate
    # Крайний случай: есть только файл key_datas — берём его папку.
    for candidate in root.rglob("key_data*"):
        if candidate.is_file():
            return candidate.parent
    return None


def unpack_tdata(archive: Path, workdir: Path) -> Path | None:
    """Распаковать архив и найти внутри папку tdata."""
    workdir.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(workdir)
    except (OSError, zipfile.BadZipFile):
        logger.warning("Не распаковал архив tdata")
        return None
    return find_tdata_dir(workdir)


def is_tdata_archive(path: Path) -> bool:
    """Архив похож на упакованный tdata."""
    try:
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
    except (OSError, zipfile.BadZipFile):
        return False
    return any(name.rsplit("/", 1)[-1].startswith("key_data") for name in names)


async def to_session(tdata_dir: Path, session_stem: Path) -> bool:
    """Собрать сессию Telethon из папки tdata.

    :param tdata_dir: папка tdata.
    :param session_stem: путь к сессии без расширения.
    :return: True, если сессия создана.
    """
    from opentele.api import UseCurrentSession
    from opentele.td import TDesktop

    session_file = session_stem.with_suffix(".session")
    session_file.unlink(missing_ok=True)

    tdesk = TDesktop(str(tdata_dir))
    if not tdesk.isLoaded():
        logger.warning("opentele не прочитал tdata")
        return False
    try:
        await tdesk.ToTelethon(session=str(session_stem), flag=UseCurrentSession)
    except Exception:
        logger.warning("Не конвертировал tdata", exc_info=True)
        return False
    return session_file.exists()