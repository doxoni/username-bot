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

from app.config import CHECK_DELAY, MAX_RETRIES, REQUEST_TIMEOUT

API_URL = "https://api.telegram.org/bot{token}/getChat?chat_id={chat_id}"

FREE = "free"
TAKEN = "taken"
ERROR = "error"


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
                    self._sleep(wait)
                    continue
                if exc.code == 400 and "chat not found" in body:
                    return FREE
                if exc.code == 400 and "user not found" in body:
                    # Иногда Telegram отвечает так вместо «chat not found».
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

    def check_many(self, usernames: list[str], on_result=None) -> list[tuple[str, str]]:
        """Проверить список имён по очереди.

        :param usernames: имена без @.
        :param on_result: функция(username, status) — вызывается после каждой проверки.
        :return: список пар (username, status) только для FREE.
        """
        free: list[tuple[str, str]] = []
        for index, username in enumerate(usernames):
            status = self.check(username)
            if on_result:
                on_result(username, status)
            if status == FREE:
                free.append((username, FREE))
            if index + 1 < len(usernames):
                self._sleep(self.delay)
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