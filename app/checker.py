# -*- coding: utf-8 -*-
"""Проверка занятости телеграм-юзернеймов через Bot API.

Логика: запрос getChat по @username.
  * Telegram ответил данными чата — имя занято;
  * ответ «chat not found» — имя свободно (и на аукционе Fragment
    его быть не может: туда попадают только зарегистрированные имена);
  * 429 «too many requests» — ждём retry_after и повторяем.
"""

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.config import CHECK_DELAY, CHECK_WORKERS, MAX_RETRIES, MAX_WAIT, REQUEST_TIMEOUT

API_URL = "https://api.telegram.org/bot{token}/getChat?chat_id={chat_id}"

FREE = "free"
TAKEN = "taken"
ERROR = "error"


class FloodWait(Exception):
    """Telegram попросил ждать слишком долго — это бан, а не пауза."""

    def __init__(self, retry_after: float) -> None:
        super().__init__(f"Telegram ограничил запросы на {retry_after:.0f} с")
        self.retry_after = retry_after


def _preview_on_t_me(username: str, timeout: float = REQUEST_TIMEOUT) -> bool | None:
    """Проверить страницу t.me: есть ли превью занятого имени.

    :return: True — имя занято, False — свободно, None — проверить не удалось.
    """
    request = urllib.request.Request(
        f"https://t.me/{urllib.parse.quote(username)}",
        headers={"User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as resp:
            html = resp.read().decode("utf-8", "replace")
    except (urllib.error.URLError, TimeoutError, OSError):
        return None
    if "tgme_page_title" in html:
        return True
    if "tgme_page_extra" in html or "tgme_page_photo_image" in html:
        return True
    return False


class UsernameChecker:
    """Проверяет юзернеймы через Bot API Telegram."""

    def __init__(
        self,
        token: str,
        delay: float = CHECK_DELAY,
        timeout: float = REQUEST_TIMEOUT,
        retries: int = MAX_RETRIES,
        sleep=time.sleep,
    ) -> None:
        self.token = token
        self.delay = delay
        self.timeout = timeout
        self.retries = retries
        self._sleep = sleep
        # Если Telegram устроил бан, сюда попадёт число секунд.
        self.flood: float | None = None

    # ---------- Один запрос ----------

    def check(self, username: str) -> str:
        """Вернуть FREE, TAKEN или ERROR для одного юзернейма."""
        url = API_URL.format(
            token=self.token,
            chat_id=urllib.parse.quote("@" + username.lstrip("@")),
        )
        for attempt in range(self.retries):
            try:
                with urllib.request.urlopen(url, timeout=self.timeout) as resp:
                    data = json.loads(resp.read().decode("utf-8", "replace"))
                if data.get("ok"):
                    return TAKEN
                return ERROR
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                if exc.code == 429:
                    wait = _retry_after(body) or self.delay * (attempt + 1) * 2
                    if wait > MAX_WAIT:
                        # Долгий бан: не засыпаем, а сообщаем наверх.
                        raise FloodWait(wait)
                    self._sleep(wait)
                    continue
                if exc.code == 400 and ("chat not found" in body or "user not found" in body):
                    # Telegram не нашёл чат — обычно имя свободно.
                    # Перепроверяем через t.me: если там есть превью,
                    # имя на самом деле занято (Bot API иногда ошибается).
                    if _preview_on_t_me(username, self.timeout):
                        return TAKEN
                    return FREE
                return ERROR
            except (urllib.error.URLError, TimeoutError, OSError):
                # Сеть подвела: пробуем ещё раз.
                if attempt + 1 < self.retries:
                    self._sleep(self.delay * (attempt + 1))
                    continue
                return ERROR
            except ValueError:
                return ERROR
        return ERROR

    # ---------- Пачка имён ----------

    def check_many(
        self, usernames: list[str], workers: int = CHECK_WORKERS, on_result=None
    ) -> list[tuple[str, str]]:
        """Проверить список имён параллельно.

        :param usernames: имена без @.
        :param workers: сколько запросов делать одновременно.
        :param on_result: функция(username, status) — вызывается после каждой проверки.
        :return: список пар (username, status) только для FREE.
        """
        free: list[tuple[str, str]] = []
        flood: float | None = None
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(self.check, username): username for username in usernames}
            for future in as_completed(futures):
                username = futures[future]
                try:
                    status = future.result()
                except FloodWait as exc:
                    # Бан: дальше проверять бессмысленно, останавливаем пачку.
                    flood = exc.retry_after
                    for pending in futures:
                        pending.cancel()
                    break
                except Exception:
                    status = ERROR
                if on_result:
                    on_result(username, status)
                if status == FREE:
                    free.append((username, FREE))
                # Пауза между запросами — защита от лимита Telegram.
                if self.delay:
                    self._sleep(self.delay)
        self.flood = flood
        return free


def _retry_after(body: str) -> float | None:
    """Вытащить retry_after из ответа 429."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    params = data.get("parameters") or {}
    value = params.get("retry_after")
    if isinstance(value, (int, float)) and value >= 0:
        return float(value) + 0.3
    return None