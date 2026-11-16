# -*- coding: utf-8 -*-
"""Поиск аккаунтов в папке sessions/.

Запуск: python -m pytest tests/ -q
"""

import json

import pytest

from app import sessions
from app.sessions import Account, list_accounts


@pytest.fixture(autouse=True)
def _no_real_legacy(tmp_path, monkeypatch):
    """Не подхватывать настоящую сессию проекта из корня.

    Без этого тесты видят legacy-аккаунт, который лежит в рабочей папке.
    """
    monkeypatch.setattr(sessions, "LEGACY_SESSION", tmp_path / "нет-легаси")


def _write_session(directory, name: str) -> None:
    """Сделать вид, что рядом лежит сессия Telethon."""
    (directory / name).write_bytes(b"SQLite format 3\x00")


def _write_json(directory, name: str, payload: dict) -> None:
    (directory / name).write_text(json.dumps(payload), encoding="utf-8")


def test_session_with_json_pair(tmp_path):
    """Аккаунт подхватывает ключи из json с другим именем."""
    _write_session(tmp_path, "272596087_telethon.session")
    _write_json(tmp_path, "272596087.json", {"app_id": 2040, "app_hash": "abc" * 10})

    accounts = list_accounts(tmp_path)

    assert len(accounts) == 1
    assert accounts[0].api_id == 2040
    assert accounts[0].api_hash == "abc" * 10
    assert accounts[0].session_path == tmp_path / "272596087_telethon"
    assert accounts[0].title == "272596087"


def test_several_sessions_are_listed(tmp_path):
    """Несколько сессий — несколько аккаунтов, по порядку имени."""
    for index in (1, 2, 3):
        stem = f"27259608{index}"
        _write_session(tmp_path, f"{stem}_telethon.session")
        _write_json(tmp_path, f"{stem}.json", {"app_id": 2040, "app_hash": str(index)})

    accounts = list_accounts(tmp_path)

    assert [account.title for account in accounts] == [
        "272596081",
        "272596082",
        "272596083",
    ]


def test_json_without_pair_falls_back_to_common_keys(tmp_path, monkeypatch):
    """Если json рядом нет — берём ключи из окружения или mtproto_keys.txt."""
    _write_session(tmp_path, "272596087_telethon.session")
    monkeypatch.setattr(sessions, "_load_keys", lambda: (777, "common-hash"))

    accounts = list_accounts(tmp_path)

    assert len(accounts) == 1
    assert (accounts[0].api_id, accounts[0].api_hash) == (777, "common-hash")


def test_no_sessions_gives_empty_list(tmp_path, monkeypatch):
    """Пустая папка и нет старой сессии — аккаунтов нет."""
    monkeypatch.setattr(sessions, "LEGACY_SESSION", tmp_path / "нет-сессии")
    assert list_accounts(tmp_path) == []


def test_empty_folder_uses_legacy_session(tmp_path, monkeypatch):
    """Пустая папка sessions/ — работаем по старой сессии в корне."""
    legacy = tmp_path / "mtproto_session.session"
    _write_session(tmp_path, "mtproto_session.session")
    monkeypatch.setattr(sessions, "LEGACY_SESSION", legacy)
    monkeypatch.setattr(sessions, "_load_keys", lambda: (1, "legacy-hash"))

    accounts = list_accounts(tmp_path)

    assert len(accounts) == 1
    assert accounts[0].session_path == legacy.with_suffix("")
    assert accounts[0].title == "mtproto_session"


def test_legacy_session_joins_folder_accounts(tmp_path, monkeypatch):
    """Старая сессия из корня — ещё один аккаунт, даже если папка не пуста."""
    root = tmp_path / "корень"
    root.mkdir()
    folder = tmp_path / "sessions"
    folder.mkdir()

    _write_session(folder, "272596087_telethon.session")
    _write_json(folder, "272596087.json", {"app_id": 2040, "app_hash": "abc"})

    legacy = root / "mtproto_session.session"
    _write_session(root, "mtproto_session.session")
    monkeypatch.setattr(sessions, "LEGACY_SESSION", legacy)
    monkeypatch.setattr(sessions, "_load_keys", lambda: (1, "legacy-hash"))

    accounts = list_accounts(folder)

    assert len(accounts) == 2
    assert [account.title for account in accounts] == ["272596087", "mtproto_session"]


def test_legacy_session_not_duplicated(tmp_path, monkeypatch):
    """Если старую сессию уже перенесли в папку — второй раз не подключаем."""
    folder = tmp_path / "sessions"
    folder.mkdir()
    root = tmp_path / "корень"
    root.mkdir()

    _write_session(folder, "272596087_telethon.session")
    _write_json(folder, "272596087.json", {"app_id": 2040, "app_hash": "abc"})
    # Та же сессия лежит и в папке, и в корне — аккаунт должен быть один.
    _write_session(folder, "mtproto_session.session")
    _write_session(root, "mtproto_session.session")
    monkeypatch.setattr(sessions, "LEGACY_SESSION", root / "mtproto_session.session")
    monkeypatch.setattr(sessions, "_load_keys", lambda: (1, "legacy-hash"))

    accounts = list_accounts(folder)

    assert len(accounts) == 2


def test_account_keeps_title_without_secret():
    """В аккаунте нет телефона и токенов — только путь и ключи приложения."""
    from pathlib import Path

    account = Account(Path("sessions/272596087_telethon"), 2040, "hash", "272596087")

    assert account.title == "272596087"
    assert account.session_path.name == "272596087_telethon"


# ---------- Приём сессии файлом ----------
def test_session_file_name_adds_extension():
    """Имя без расширения получает .session, чужой путь отбрасывается."""
    assert sessions.session_file_name("272596087_telethon") == "272596087_telethon.session"
    assert sessions.session_file_name("phone.session") == "phone.session"
    assert sessions.session_file_name("C:\\evil\\phone.session") == "phone.session"


def test_save_session_writes_to_folder(tmp_path, monkeypatch):
    """Присланный файл ложится в sessions/ под безопасным именем."""
    monkeypatch.setattr(sessions, "SESSION_DIR", tmp_path / "sessions")

    path = sessions.save_session("../../phone.session", b"SQLite format 3\x00")

    assert path == tmp_path / "sessions" / "phone.session"
    assert path.read_bytes().startswith(b"SQLite format 3")


def test_account_from_file_uses_common_keys(tmp_path, monkeypatch):
    """Аккаунт собирается по файлу, ключи берутся общие."""
    monkeypatch.setattr(sessions, "_load_keys", lambda: (555, "common"))
    session = tmp_path / "272596099.session"
    session.write_bytes(b"SQLite format 3\x00")

    account = sessions.account_from_file(session)

    assert account is not None
    assert account.api_id == 555
    assert account.title == "272596099"


# ---------- Приём ключей файлом ----------
def test_json_file_name_adds_extension():
    """Имя без расширения получает .json, чужой путь отбрасывается."""
    assert sessions.json_file_name("272596087") == "272596087.json"
    assert sessions.json_file_name("keys.json") == "keys.json"
    assert sessions.json_file_name("C:\\evil\\keys.json") == "keys.json"


def test_save_json_writes_to_folder(tmp_path, monkeypatch):
    """Присланный файл ключей ложится в sessions/ под безопасным именем."""
    monkeypatch.setattr(sessions, "SESSION_DIR", tmp_path / "sessions")

    path = sessions.save_json("../../272596087.json", b'{"app_id": 1}')

    assert path == tmp_path / "sessions" / "272596087.json"
    assert path.read_bytes() == b'{"app_id": 1}'


def test_find_session_for_json_exact(tmp_path):
    """Сессия с тем же именем, что и json, находится."""
    (tmp_path / "272596087.session").write_bytes(b"SQLite format 3\x00")

    found = sessions.find_session_for_json(tmp_path / "272596087.json")

    assert found == tmp_path / "272596087.session"


def test_find_session_for_json_telethon_suffix(tmp_path):
    """Сессия с суффиксом _telethon тоже находится по json."""
    (tmp_path / "272596087_telethon.session").write_bytes(b"SQLite format 3\x00")

    found = sessions.find_session_for_json(tmp_path / "272596087.json")

    assert found == tmp_path / "272596087_telethon.session"


def test_find_session_for_json_missing(tmp_path):
    """Сессии для ключей нет — возвращается None."""
    assert sessions.find_session_for_json(tmp_path / "272596087.json") is None