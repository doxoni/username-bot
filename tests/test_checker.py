# -*- coding: utf-8 -*-
"""Тесты проверки занятости имён (страница t.me мокается)."""

import io
import urllib.error

from app.checker import ERROR, FREE, TAKEN, UsernameChecker, _preview_on_t_me


class FakeResponse(io.BytesIO):
    """Ответ t.me для мока urlopen."""

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


TAKEN_HTML = '<div class="tgme_page_title">Durov</div>'
FREE_HTML = '<div class="tgme_page_wrap">...</div>'


def make_checker(sleep=None):
    return UsernameChecker(delay=0, sleep=sleep or (lambda s: None))


def test_taken(monkeypatch):
    """На t.me есть превью — имя занято."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: FakeResponse(TAKEN_HTML.encode())
    )
    assert make_checker().check("durov") == TAKEN


def test_free(monkeypatch):
    """Превью нет — имя свободно."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: FakeResponse(FREE_HTML.encode())
    )
    assert make_checker().check("zzzqqqxy") == FREE


def test_preview_true_for_title(monkeypatch):
    """Страница с заголовком — занято."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: FakeResponse(TAKEN_HTML.encode())
    )
    assert _preview_on_t_me("durov") is True


def test_preview_false_for_bare_page(monkeypatch):
    """Пустая страница t.me — свободно."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: FakeResponse(FREE_HTML.encode())
    )
    assert _preview_on_t_me("zzzqqqxy") is False


def test_preview_true_for_extra(monkeypatch):
    """Блок extra — тоже признак занятого имени."""
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *a, **k: FakeResponse(b'<div class="tgme_page_extra">x</div>'),
    )
    assert _preview_on_t_me("durov") is True


def test_network_error_gives_error(monkeypatch):
    """Сеть недоступна — ERROR, бот не падает."""

    def fake_urlopen(*args, **kwargs):
        raise urllib.error.URLError("нет сети")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert make_checker().check("baka") == ERROR


def test_http_error_gives_error(monkeypatch):
    """Ошибка сервера — ERROR."""

    def fake_urlopen(*args, **kwargs):
        raise urllib.error.HTTPError(
            url="https://t.me/baka", code=500, msg="err", hdrs=None, fp=io.BytesIO(b"")
        )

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