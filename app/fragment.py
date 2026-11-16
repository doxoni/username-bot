# -*- coding: utf-8 -*-
"""Данные с аукциона Fragment (fragment.com).

Страница поиска https://fragment.com/?query=<префикс> отдаёт список
юзернеймов, начинающихся с этого префикса, с ценой и статусом:
  * «Sale price»   — за сколько имя уже продано;
  * «Minimum bid»  — текущая минимальная ставка (сколько стоит сейчас);
  * статус Sold / Available.

Авторизация не нужна: данные видны в HTML без входа.
"""

import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from functools import partial

SEARCH_URL = "https://fragment.com/?query={query}"
USER_AGENT = "Mozilla/5.0"

# Сколько секунд держим готовый список дешёвых имён, чтобы повторное нажатие
# кнопки отвечало мгновенно, а не дёргало Fragment снова.
CHEAP_CACHE_TTL = 900

# Кэш: ключ (max_price, limit) -> (момент, список).
_cheap_cache: dict[tuple, tuple[float, list["Record"]]] = {}

# Сколько страниц качаем одновременно. 27 запросов в 8 потоков — быстрее,
# чем по одному, и Fragment не успевает придушить.
_CHEAP_WORKERS = 10

# Префиксы для обхода: пустой запрос (выдаёт «избранное») плюс все латинские
# буквы. Одной буквы Fragment отдаёт немного, но вместе они покрывают все
# 4-символьные лоты, которые сейчас выставлены.
CHEAP_PREFIXES = [""] + [chr(code) for code in range(ord("a"), ord("z") + 1)]

_ROW_RE = re.compile(r'<tr class="tm-row-selectable">(.*?)</tr>', re.S)
_NAME_RE = re.compile(r'tm-value">([^<]+)<')
_PRICE_RE = re.compile(r'icon-ton">([^<]+)<')
_KIND_RE = re.compile(r'table-cell-desc">(Sale price|Minimum bid)<')
_STATUS_RE = re.compile(r'tm-status-(?:unavail|avail)">([^<]+)<')
_DATE_RE = re.compile(r'<time datetime="([^"]+)"')

SALE_PRICE = "Sale price"
MIN_BID = "Minimum bid"


class Record:
    """Одна запись с Fragment: имя, цена, тип цены, статус."""

    __slots__ = ("name", "price", "kind", "status", "date")

    def __init__(self, name, price, kind, status, date):
        self.name = name
        self.price = price
        self.kind = kind
        self.status = status
        self.date = date

    def __repr__(self) -> str:
        return f"Record({self.name!r}, {self.price}, {self.kind!r}, {self.status!r})"


def _parse_price(text: str) -> float | None:
    """«6,017» -> 6017.0; «-» -> None."""
    cleaned = text.replace(",", "").replace(" ", "").strip()
    try:
        return float(cleaned)
    except ValueError:
        return None


def _parse_row(body: str) -> Record | None:
    """Разобрать одну карточку из HTML."""
    name_match = _NAME_RE.search(body)
    if not name_match:
        return None
    name = name_match.group(1).strip().lstrip("@")
    if not name:
        return None

    price_match = _PRICE_RE.search(body)
    price = _parse_price(price_match.group(1)) if price_match else None

    kind_match = _KIND_RE.search(body)
    kind = kind_match.group(1) if kind_match else ""

    status_match = _STATUS_RE.search(body)
    status = status_match.group(1).strip() if status_match else ""

    date_match = _DATE_RE.search(body)
    date = date_match.group(1) if date_match else ""

    return Record(name, price, kind, status, date)


def fetch(query: str, timeout: float = 15.0) -> list[Record]:
    """Вернуть записи со страницы поиска Fragment по префиксу."""
    url = SEARCH_URL.format(query=urllib.parse.quote(query))
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return []

    records = []
    for match in _ROW_RE.finditer(html):
        record = _parse_row(match.group(1))
        if record:
            records.append(record)
    return records


def find_similar(name: str, prefix_len: int = 4, limit: int = 20) -> list[Record]:
    """Найти на Fragment имена, похожие на name (по первым prefix_len буквам)."""
    prefix = name[:prefix_len]
    if len(prefix) < 2:
        return []
    records = fetch(prefix)
    return records[:limit]


def average_price(records: list[Record], kind: str = SALE_PRICE) -> float | None:
    """Средняя цена записей нужного типа (по умолчанию — проданных)."""
    prices = [r.price for r in records if r.kind == kind and r.price is not None]
    if not prices:
        return None
    return round(sum(prices) / len(prices), 2)


def summary(name: str, prefix_len: int = 4, limit: int = 20) -> dict:
    """Собрать сводку по похожим именам для вывода в чат."""
    records = find_similar(name, prefix_len=prefix_len, limit=limit)
    sold = [r for r in records if r.kind == SALE_PRICE]
    current = [r for r in records if r.kind == MIN_BID]
    return {
        "records": records,
        "sold": sold,
        "current": current,
        "avg_sold": average_price(records, SALE_PRICE),
        "avg_current": average_price(records, MIN_BID),
    }


# ---------- Дешёвые 4-символьные лоты ----------
def _collect_cheap(prefix: str, timeout: float = 8.0) -> list[Record]:
    """Записи с одной страницы поиска (пустой список при ошибке сети)."""
    return fetch(prefix, timeout=timeout)


def cheap_four_char(
    max_price: float | None = None,
    limit: int = 30,
    timeout: float = 8.0,
    use_cache: bool = True,
) -> list[Record]:
    """Вернуть дешёвые 4-символьные юзернеймы с Fragment.

    У поиска Fragment нет фильтра по длине имени, поэтому обходим страницы
    по всем латинским буквам и пустому запросу, собираем имена ровно из
    четырёх символов и оставляем самые дешёвые (по минимальной цене).

    Результат кэшируется на CHEAP_CACHE_TTL секунд: повторное нажатие кнопки
    отвечает мгновенно, не дёргая Fragment снова.

    :param max_price: верхняя граница цены в TON (включительно); None — без границы.
    :param limit: сколько записей вернуть максимум.
    :param use_cache: брать из кэша, если он свежий.
    :return: список Record, отсортированный по цене по возрастанию.
    """
    key = (max_price, limit)
    now = time.monotonic()
    if use_cache:
        cached = _cheap_cache.get(key)
        if cached is not None and now - cached[0] < CHEAP_CACHE_TTL:
            return list(cached[1])

    best: dict[str, Record] = {}
    worker = partial(_collect_cheap, timeout=timeout)
    with ThreadPoolExecutor(max_workers=_CHEAP_WORKERS) as pool:
        for records in pool.map(worker, CHEAP_PREFIXES):
            for record in records:
                if len(record.name) != 4 or record.price is None:
                    continue
                if max_price is not None and record.price > max_price:
                    continue
                current = best.get(record.name)
                if current is None or record.price < current.price:
                    best[record.name] = record
    items = sorted(best.values(), key=lambda r: (r.price, r.name))[:limit]

    _cheap_cache[key] = (time.monotonic(), items)
    return items