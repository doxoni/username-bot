# -*- coding: utf-8 -*-
"""Сбросить счётчик найденных юзернеймов (квота снова полная).

Запуск: python reset_quota.py [user_id]

 без id — обнулить счётчик у всех;
 с id — только у этого пользователя.
Лимит (сколько всего можно получить) не меняется.
"""
import sys

from app import quota


def main(argv: list[str]) -> int:
    quota.init_db()

    user_id = None
    if argv:
        try:
            user_id = int(argv[0])
        except ValueError:
            print("user_id должен быть числом")
            return 1

    changed = quota.reset_used(user_id)
    print(f"Сброшено записей: {changed}")
    for row_user_id, limit, used in quota.list_all():
        print(f"{row_user_id}: {used} из {limit}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))