# -*- coding: utf-8 -*-
"""Тесты модуля Fragment (HTML мокается)."""

import io

import pytest

import app.fragment as fragment
from app.fragment import (
    MIN_BID,
    SALE_PRICE,
    Record,
    average_price,
    cheap_four_char,
    fetch,
    find_similar,
    summary,
)


@pytest.fixture(autouse=True)
def _clear_cheap_cache():
    """Кэш дешёвых имён общий для модуля — чистим перед каждым тестом."""
    fragment._cheap_cache.clear()
    yield
    fragment._cheap_cache.clear()


HTML = """
<tr class="tm-row-selectable">
  <td><a href="/username/tora" class="table-cell">
    <div class="table-cell-value tm-value">@tora</div>
  </a></td>
  <td class="thin-last-col"><a href="/username/tora" class="table-cell">
    <div class="table-cell-value tm-value icon-before icon-ton">6,017</div>
    <div class="table-cell-desc">Sale price</div>
  </a></td>
  <td class="wide-last-col wide-only"><a href="/username/tora" class="table-cell">
    <div class="table-cell-value tm-value tm-status-unavail">Sold</div>
    <div class="table-cell-desc"><time datetime="2026-03-24T05:58:59+00:00">24 Mar 2026</time></div>
  </a></td>
</tr>
<tr class="tm-row-selectable">
  <td><a href="/username/toral" class="table-cell">
    <div class="table-cell-value tm-value">@toral</div>
  </a></td>
  <td class="thin-last-col"><a href="/username/toral" class="table-cell">
    <div class="table-cell-value tm-value icon-before icon-ton">771</div>
    <div class="table-cell-desc">Minimum bid</div>
  </a></td>
  <td class="wide-last-col wide-only"><a href="/username/toral" class="table-cell">
    <div class="table-cell-value tm-value tm-status-avail">Available</div>
  </a></td>
</tr>
"""


class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_fetch_parses_rows(monkeypatch):
    """Парсинг карточек: имя, цена, тип, статус, дата."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: FakeResponse(HTML.encode())
    )
    records = fetch("tora")
    assert len(records) == 2

    first = records[0]
    assert first.name == "tora"
    assert first.price == pytest.approx(6017)
    assert first.kind == SALE_PRICE
    assert first.status == "Sold"
    assert first.date.startswith("2026-03-24")

    second = records[1]
    assert second.name == "toral"
    assert second.kind == MIN_BID
    assert second.price == pytest.approx(771)


def test_average_price_by_kind(monkeypatch):
    """Средняя считается отдельно по проданным и по текущим."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: FakeResponse(HTML.encode())
    )
    records = fetch("tora")
    assert average_price(records, SALE_PRICE) == pytest.approx(6017)
    assert average_price(records, MIN_BID) == pytest.approx(771)
    assert average_price([], SALE_PRICE) is None


def test_network_error_gives_empty(monkeypatch):
    """Сеть недоступна — пустой список, бот не падает."""
    def fake_urlopen(*args, **kwargs):
        raise OSError("нет сети")

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    assert fetch("tora") == []


def test_find_similar_uses_prefix(monkeypatch):
    """Поиск похожих идёт по первым символам имени."""
    seen = {}

    def fake_fetch(query, timeout=15.0):
        seen["query"] = query
        return []

    monkeypatch.setattr("app.fragment.fetch", fake_fetch)
    find_similar("toran", prefix_len=4)
    assert seen["query"] == "tora"


def test_summary(monkeypatch):
    """Сводка содержит записи и средние цены."""
    monkeypatch.setattr(
        "urllib.request.urlopen", lambda *a, **k: FakeResponse(HTML.encode())
    )
    info = summary("tora")
    assert len(info["records"]) == 2
    assert info["avg_sold"] == pytest.approx(6017)
    assert info["avg_current"] == pytest.approx(771)


# ---------- Дешёвые 4-символьные ----------
def _record(name, price, kind=MIN_BID):
    return Record(name, price, kind, "Available", "")


def test_cheap_four_char_filters_and_sorts(monkeypatch):
    """Оставляет только 4-символьные дешёвые, сортирует по цене, дедуп."""
    pages = {
        "": [_record("lead", 10499), _record("tips", 79900)],
        "a": [_record("aban", 5050), _record("ajay", 5050), _record("toolong", 100)],
        "b": [_record("baku", 5050), _record("aban", 4000)],  # дубль дешевле
        "c": [_record("coop", 100000)],
    }

    def fake_fetch(query, timeout=15.0):
        return pages.get(query, [])

    monkeypatch.setattr("app.fragment.fetch", fake_fetch)
    result = cheap_four_char(max_price=7000, limit=30)

    names = [r.name for r in result]
    # только 4-символьные и дешёвые
    assert names == ["aban", "ajay", "baku"]
    # aban взят по минимальной цене (4000)
    assert result[0].price == pytest.approx(4000)
    # сортировка по цене
    assert [r.price for r in result] == [4000, 5050, 5050]


def test_cheap_four_char_limit(monkeypatch):
    """Не возвращает больше limit записей."""
    page = [_record(f"ab{n:02d}", 1000 + n) for n in range(10)]
    monkeypatch.setattr("app.fragment.fetch", lambda q, timeout=15.0: page if q == "" else [])
    assert len(cheap_four_char(max_price=7000, limit=3)) == 3


def test_cheap_four_char_no_price_skipped(monkeypatch):
    """Записи без цены пропускаются."""
    page = [_record("nope", None), _record("yepy", 500)]
    monkeypatch.setattr("app.fragment.fetch", lambda q, timeout=15.0: page if q == "" else [])
    result = cheap_four_char(max_price=7000)
    assert [r.name for r in result] == ["yepy"]