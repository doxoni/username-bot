# -*- coding: utf-8 -*-
"""Проверка занятости телеграм-юзернеймов через t.me.

Bot API getChat для несуществующих имён Telegram считает подбором и
выдаёт бан на сутки (429 с retry_after ~85000 секунд). Поэтому
проверяем страницу t.me/<username>:
  * есть превью (tgme_page_title) — имя занято;
  * превью нет — свободно;
  * сеть подвела — ERROR.

Страница отдаётся без авторизации, лимиты на неё мягкие.
"""

import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.config import CHECK_DELAY, CHECK_WORKERS, REQUEST_TIMEOUT

FREE = "free"
TAKEN = "taken"
ERROR = "error"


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
    """Проверяет юзернеймы через страницу t.me."""

    def __init__(
        self,
        delay: float = CHECK_DELAY,
        timeout: float = REQUEST_TIMEOUT,
        sleep=time.sleep,
    ) -> None:
        self.delay = delay
        self.timeout = timeout
        self._sleep = sleep

    # ---------- Один запрос ----------

    def check(self, username: str) -> str:
        """Вернуть FREE, TAKEN или ERROR для одного юзернейма."""
        preview = _preview_on_t_me(username, self.timeout)
        if preview is True:
            return TAKEN
        if preview is False:
            return FREE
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
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(self.check, username): username for username in usernames}
            for future in as_completed(futures):
                username = futures[future]
                try:
                    status = future.result()
                except Exception:
                    status = ERROR
                if on_result:
                    on_result(username, status)
                if status == FREE:
                    free.append((username, FREE))
                # Пауза между запросами — защита от лимита t.me.
                if self.delay:
                    self._sleep(self.delay)
        return free