# -*- coding: utf-8 -*-
"""Выдать или забрать права админа (команда /ad в боте).

Запуск: python set_admin.py <user_id> [off]

 без «off» — сделать админом, с «off» — убрать.
"""
import sys

from app.quota import set_admin


def main(argv: list[str]) -> int:
    if not argv:
        print("Использование: python set_admin.py <user_id> [off]")
        return 1
    try:
        user_id = int(argv[0])
    except ValueError:
        print("user_id должен быть числом")
        return 1

    admin = not (len(argv) > 1 and argv[1].lower() in ("off", "0", "нет", "remove"))
    set_admin(user_id, admin)
    print(f"Права админа {'выданы' if admin else 'сняты'}: {user_id}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))