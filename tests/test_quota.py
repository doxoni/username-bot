# -*- coding: utf-8 -*-
"""Квоты: выдача через /ad, списание найденных имён.

Запуск: python -m pytest tests/ -q
"""

import threading

import pytest

from app import quota


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Чистая база квот в tmp_path."""
    monkeypatch.setattr(quota, "DB_PATH", tmp_path / "quota.db")
    monkeypatch.setattr(quota, "ADMINS_FILE", tmp_path / "admins.txt")
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    quota.init_db()
    return tmp_path


# ---------- Квоты ----------

def test_without_quota_nothing_is_allowed(db):
    """Квоты не выдавали — поиск не запускается."""
    assert quota.get(1) is None
    assert quota.remaining(1) == 0


def test_set_limit(db):
    quota.set_limit(1, 50)
    assert quota.get(1) == (50, 0)
    assert quota.remaining(1) == 50


def test_take_spends_until_limit(db):
    quota.set_limit(1, 2)
    assert quota.take(1) == 1
    assert quota.remaining(1) == 1
    assert quota.take(1) == 1
    assert quota.take(1) == 0
    assert quota.remaining(1) == 0
    assert quota.get(1) == (2, 2)


def test_new_limit_keeps_spent(db):
    """Новая квота не обнуляет уже израсходованное."""
    quota.set_limit(1, 5)
    quota.take(1, 3)
    quota.set_limit(1, 10)
    assert quota.get(1) == (10, 3)
    assert quota.remaining(1) == 7


def test_zero_limit_blocks(db):
    quota.set_limit(1, 5)
    quota.take(1)
    quota.set_limit(1, 0)
    assert quota.remaining(1) == 0


def test_add_limit(db):
    quota.set_limit(1, 5)
    assert quota.add_limit(1, 3) == 8
    assert quota.remaining(1) == 8


def test_take_more_than_left_takes_nothing(db):
    quota.set_limit(1, 1)
    assert quota.take(1, 5) == 0
    assert quota.get(1) == (1, 0)


def test_take_is_safe_when_several_searches_run(db):
    """Параллельные поиски не могут уйти в минус."""
    quota.set_limit(1, 100)
    taken: list[int] = []

    def worker() -> None:
        for _ in range(10):
            if quota.take(1):
                taken.append(1)

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(taken) == 100
    assert quota.get(1) == (100, 100)


def test_reset_used_frees_quota(db):
    """Сброс счётчика возвращает всю квоту, лимит не трогает."""
    quota.set_limit(1, 10)
    quota.take(1, 8)
    assert quota.remaining(1) == 2

    assert quota.reset_used(1) == 1
    assert quota.get(1) == (10, 0)
    assert quota.remaining(1) == 10


def test_reset_used_for_everyone(db):
    quota.set_limit(1, 5)
    quota.set_limit(2, 5)
    quota.take(1, 2)
    quota.take(2, 1)

    assert quota.reset_used() == 2
    assert quota.remaining(1) == 5
    assert quota.remaining(2) == 5


def test_list_all(db):
    quota.set_limit(1, 5)
    quota.take(1, 2)
    quota.set_limit(2, 7)

    rows = quota.list_all()

    assert rows == [(1, 5, 2), (2, 7, 0)]


# ---------- История выданных имён ----------

def test_remembered_name_is_not_offered_twice(db):
    quota.remember("baka", 1)
    quota.remember("tori", 1)
    assert quota.found_names() == {"baka", "tori"}

    # Повторное добавление не создаёт дубль.
    quota.remember("baka", 2)
    assert quota.found_names() == {"baka", "tori"}


def test_forget_found_clears_history(db):
    quota.remember("baka", 1)
    quota.remember("tori", 1)
    assert quota.forget_found() == 2
    assert quota.found_names() == set()


def test_found_history_is_shared_between_users(db):
    """Имя, выданное одному, другому уже не предлагаем."""
    quota.remember("baka", 1)
    assert "baka" in quota.found_names()


# ---------- Админы ----------

def test_admin_file(db):
    assert quota.is_admin(5) is False
    assert quota.set_admin(5) is True
    assert quota.is_admin(5) is True
    assert quota.set_admin(5) is False  # уже админ
    assert quota.set_admin(5, False) is True
    assert quota.is_admin(5) is False


def test_admin_ids_from_env(db, monkeypatch):
    monkeypatch.setenv("ADMIN_IDS", "1, 2")
    assert quota.is_admin(1) is True
    assert quota.is_admin(2) is True
    assert quota.is_admin(3) is False


def test_admin_file_ignores_comments(db):
    quota.set_admin(5)
    quota.ADMINS_FILE.write_text("# список\n5\n", encoding="utf-8")
    assert quota.read_admin_ids() == [5]