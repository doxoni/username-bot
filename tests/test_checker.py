# -*- coding: utf-8 -*-
"""Тесты проверки занятости имён (Bot API мокается)."""

import io
import json
import urllib.error

import pytest

from app.checker import ERROR, FREE, TAKEN, FloodWait, UsernameChecker, _retry_after


class FakeResponse(io.BytesIO):
    """Ответ Telegram для мока urlopen."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _http_error(code: int, body: str) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        url="https://api.telegram.org", code=code, msg=body, hdrs=None, fp=io.BytesIO(body.encode())
    )


def make_checker(sleep=None):
    return UsernameChecker("TOKEN", delay=0, retries=3, sleep=sleep or (lambda s: None))


def test_taken(monkeypatch):
    """Telegram ответил данными чата — имя занято."""
    body = json.dumps({"ok": True, "result": {"id": 1, "username": "baka"}})
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResponse(body.encode()))
    assert make_checker().check("baka") == TAKEN


def test_free_chat_not_found(monkeypatch):
    """«chat not found» — имя свободно."""
    body = json.dumps({"ok": False, "description": "Bad Request: chat not found"})

    def fake_urlopen(*args, **kwargs):
        raise _http_error(400, body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("app.checker._preview_on_t_me", lambda *a, **k: False)
    assert make_checker().check("baka") == FREE


def test_free_user_not_found(monkeypatch):
    """«user not found» тоже считаем свободным."""
    body = json.dumps({"ok": False, "description": "Bad Request: user not found"})

    def fake_urlopen(*args, **kwargs):
        raise _http_error(400, body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("app.checker._preview_on_t_me", lambda *a, **k: False)
    assert make_checker().check("baka") == FREE


def test_t_me_preview_means_taken(monkeypatch):
    """getChat говорит «свободно», но t.me показывает превью — занято."""
    body = json.dumps({"ok": False, "description": "Bad Request: chat not found"})

    def fake_urlopen(*args, **kwargs):
        raise _http_error(400, body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("app.checker._preview_on_t_me", lambda *a, **k: True)
    assert make_checker().check("baka") == TAKEN


def test_retry_after_429(monkeypatch):
    """При 429 ждём retry_after и повторяем запрос."""
    calls = {"sleep": [], "urlopen": 0}

    def fake_urlopen(*args, **kwargs):
        calls["urlopen"] += 1
        if calls["urlopen"] == 1:
            body = json.dumps({"ok": False, "parameters": {"retry_after": 7}})
            raise _http_error(429, body)
        raise _http_error(
            400, json.dumps({"ok": False, "description": "Bad Request: chat not found"})
        )

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    monkeypatch.setattr("app.checker._preview_on_t_me", lambda *a, **k: False)
    checker = make_checker(sleep=calls["sleep"].append)
    assert checker.check("baka") == FREE
    assert calls["sleep"], "должна быть пауза перед повтором"
    assert calls["sleep"][0] >= 7


def test_network_error_gives_error(monkeypatch):
    """Сеть недоступна после всех попыток — ERROR."""
    def fake_urlopen(*args, **kwargs):
        raise urllib.error.URLError("нет сети")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert make_checker().check("baka") == ERROR


def test_flood_wait_is_not_slept(monkeypatch):
    """Долгий бан: бот не спит, а поднимает FloodWait."""
    body = json.dumps({"ok": False, "parameters": {"retry_after": 100}})
    calls = {"sleep": []}

    def fake_urlopen(*args, **kwargs):
        raise _http_error(429, body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    checker = make_checker(sleep=calls["sleep"].append)
    with pytest.raises(FloodWait):
        checker.check("baka")
    assert calls["sleep"] == [], "при бане спать нельзя"


def test_other_http_error_gives_error(monkeypatch):
    """Неожиданный код ответа — ERROR."""
    def fake_urlopen(*args, **kwargs):
        raise _http_error(500, "Internal Server Error")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert make_checker().check("baka") == ERROR


def test_check_many_returns_only_free(monkeypatch):
    """check_many возвращает только свободные и зовёт on_result."""
    statuses = {"aaa": FREE, "bbb": TAKEN, "ccc": FREE}

    def fake_check(self, username):
        return statuses[username]

    monkeypatch.setattr(UsernameChecker, "check", fake_check)
    seen = []
    free = make_checker().check_many(
        ["aaa", "bbb", "ccc"], workers=2, on_result=lambda u, s: seen.append((u, s))
    )
    assert {u for u, _ in free} == {"aaa", "ccc"}
    assert len(seen) == 3


def test_check_many_stops_on_flood(monkeypatch):
    """Бан посреди пачки: останавливаемся и запоминаем время бана."""
    body = json.dumps({"ok": False, "parameters": {"retry_after": 100}})

    def fake_urlopen(*args, **kwargs):
        raise _http_error(429, body)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    checker = make_checker()
    assert checker.check_many(["aaa", "bbb", "ccc"]) == []
    assert checker.flood is not None


def test_retry_after_helper():
    """Разбор retry_after из тела ответа."""
    body = json.dumps({"ok": False, "parameters": {"retry_after": 3}})
    assert _retry_after(body) == pytest.approx(3.3, abs=0.01)
    assert _retry_after("мусор") is None