# -*- coding: utf-8 -*-
"""Забыть все имена, которые бот уже выдавал.

Запуск: python forget_found.py

После этого бот снова сможет предлагать те же имена. Квоты не трогаются.
"""
import sys

from app import quota


def main() -> int:
    quota.init_db()
    count = quota.found_names()
    removed = quota.forget_found()
    print(f"Забыто имён: {removed} (в памяти было {len(count)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())