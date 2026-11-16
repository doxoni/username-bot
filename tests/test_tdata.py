# -*- coding: utf-8 -*-
"""Разбор tdata: поиск папки, распаковка архива.

Запуск: python -m pytest tests/ -q
"""

import zipfile

from app import tdata


def test_looks_like_tdata_recognises_desktop_files():
    """Файлы Telegram Desktop узнаются по имени."""
    assert tdata.looks_like_tdata("key_datas")
    assert tdata.looks_like_tdata("key_data")
    assert tdata.looks_like_tdata("settings0s")
    assert tdata.looks_like_tdata("user_data")
    assert tdata.looks_like_tdata("D877F783D5D3EF8C")
    assert tdata.looks_like_tdata("tdata/key_datas")


def test_looks_like_tdata_rejects_sessions():
    """Обычные файлы бота за tdata не принимаются."""
    assert not tdata.looks_like_tdata("272596087_telethon.session")
    assert not tdata.looks_like_tdata("272596087.json")
    assert not tdata.looks_like_tdata("keys.json")


def test_find_tdata_dir_in_root(tmp_path):
    """Папка tdata может быть и корнем распаковки."""
    (tmp_path / "key_datas").write_bytes(b"x")

    assert tdata.find_tdata_dir(tmp_path) == tmp_path


def test_find_tdata_dir_nested(tmp_path):
    """Папка tdata внутри архива (Telegram Desktop/tdata) находится."""
    nested = tmp_path / "Telegram Desktop" / "tdata"
    nested.mkdir(parents=True)
    (nested / "key_datas").write_bytes(b"x")

    assert tdata.find_tdata_dir(tmp_path) == nested


def test_find_tdata_dir_missing(tmp_path):
    """Без файлов tdata папка не находится."""
    (tmp_path / "readme.txt").write_text("x", encoding="utf-8")

    assert tdata.find_tdata_dir(tmp_path) is None


def test_is_tdata_archive(tmp_path):
    """Архив с key_datas внутри узнаётся как tdata."""
    archive = tmp_path / "tdata.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("tdata/key_datas", "x")

    assert tdata.is_tdata_archive(archive) is True


def test_is_tdata_archive_without_tdata(tmp_path):
    """Обычный архив за tdata не считается."""
    archive = tmp_path / "other.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("readme.txt", "x")

    assert tdata.is_tdata_archive(archive) is False


def test_unpack_tdata(tmp_path):
    """Архив распаковывается, папка tdata находится."""
    archive = tmp_path / "tdata.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("tdata/key_datas", "x")
        zf.writestr("tdata/settings0s", "x")

    found = tdata.unpack_tdata(archive, tmp_path / "unpacked")

    assert found == tmp_path / "unpacked" / "tdata"
    assert (found / "key_datas").exists()