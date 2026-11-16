# -*- coding: utf-8 -*-
"""Облачное хранилище сессий: скачать при старте, сохранить новую.

Запуск: python -m pytest tests/ -q
"""

import base64

import pytest

from app import store


@pytest.fixture(autouse=True)
def _no_cloud(monkeypatch):
    """По умолчанию облака нет — тесты включают его сами."""
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GIST_ID", raising=False)


def _turn_on(monkeypatch):
    """Включить облако в тесте."""
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    monkeypatch.setenv("GIST_ID", "g1")


def test_disabled_without_token(monkeypatch, tmp_path):
    """Без токена хранилище молча выключено."""
    monkeypatch.setenv("GIST_ID", "g1")

    assert store.enabled() is False
    assert store.restore_sessions() == 0


def test_disabled_without_gist(monkeypatch):
    """Без id гиста хранилища тоже нет."""
    monkeypatch.setenv("GITHUB_TOKEN", "t")

    assert store.enabled() is False


def test_restore_writes_sessions(tmp_path, monkeypatch):
    """Скачанные из облака сессии ложатся в sessions/."""
    _turn_on(monkeypatch)
    monkeypatch.setattr(store, "SESSION_DIR", tmp_path / "sessions")
    payload = base64.b64encode(b"SQLite format 3\x00").decode()
    monkeypatch.setattr(
        store,
        "_call",
        lambda method, path, body=None: (200, {"files": {"a.session": {"content": payload}}}),
    )

    assert store.restore_sessions() == 1
    restored = (tmp_path / "sessions" / "a.session").read_bytes()
    assert restored.startswith(b"SQLite format 3")


def test_restore_skips_not_session(tmp_path, monkeypatch):
    """Файлы без расширения .session в облаке не трогаем."""
    _turn_on(monkeypatch)
    monkeypatch.setattr(store, "SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(
        store,
        "_call",
        lambda method, path, body=None: (200, {"files": {"readme.txt": {"content": ""}}}),
    )

    assert store.restore_sessions() == 0


def test_restore_writes_json_keys(tmp_path, monkeypatch):
    """Ключи аккаунтов (.json) из облака тоже восстанавливаются."""
    _turn_on(monkeypatch)
    monkeypatch.setattr(store, "SESSION_DIR", tmp_path / "sessions")
    payload = base64.b64encode(b'{"app_id": 1}').decode()
    monkeypatch.setattr(
        store,
        "_call",
        lambda method, path, body=None: (
            200,
            {"files": {"272596087.json": {"content": payload}}},
        ),
    )

    assert store.restore_sessions() == 1
    restored = (tmp_path / "sessions" / "272596087.json").read_bytes()
    assert restored == b'{"app_id": 1}'


def test_restore_survives_cloud_error(tmp_path, monkeypatch):
    """Облако недоступно — бот работает без сессий, а не падает."""
    _turn_on(monkeypatch)
    monkeypatch.setattr(store, "SESSION_DIR", tmp_path / "sessions")
    monkeypatch.setattr(store, "_call", lambda method, path, body=None: (500, {}))

    assert store.restore_sessions() == 0


def test_backup_sends_file_to_cloud(tmp_path, monkeypatch):
    """Новая сессия уходит в облако base64-строкой."""
    _turn_on(monkeypatch)
    session = tmp_path / "b.session"
    session.write_bytes(b"SQLite format 3\x00")

    calls: list[tuple] = []

    def fake_call(method, path, body=None):
        calls.append((method, path, body))
        return 200, {}

    monkeypatch.setattr(store, "_call", fake_call)

    assert store.backup_session(session) is True
    assert calls[0][0] == "PATCH"
    sent = calls[0][2]["files"]["b.session"]["content"]
    assert base64.b64decode(sent) == b"SQLite format 3\x00"


def test_backup_survives_cloud_error(tmp_path, monkeypatch):
    """Облако отказало — сессия осталась локально, бот не падает."""
    _turn_on(monkeypatch)
    session = tmp_path / "b.session"
    session.write_bytes(b"x")
    monkeypatch.setattr(store, "_call", lambda method, path, body=None: (500, {}))

    assert store.backup_session(session) is False


def test_backup_off_when_disabled(tmp_path, monkeypatch):
    """Без настроек облака функция ничего не делает."""
    session = tmp_path / "b.session"
    session.write_bytes(b"x")

    assert store.backup_session(session) is False