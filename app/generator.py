# -*- coding: utf-8 -*-
"""Генератор читабельных телеграм-юзернеймов.

Имена складываются из букв по схеме «согласная-гласная»
(baka, tori, vume) — такие легко прочитать и запомнить.
Цифры и подчёркивания не используются: Telegram их разрешает,
но пользователь просил только буквы.
"""

import random

# Гласные и согласные для чтения. Буквы q, x, y убраны:
# в коротких именах они почти не встречаются в читаемом виде.
VOWELS = "aeiou"
CONSONANTS = "bcdfghjklmnprstvz"

# Минимальная и максимальная длина обычного юзернейма в Telegram.
MIN_LENGTH = 5
MAX_LENGTH = 32


def _make_name(length: int, rng: random.Random) -> str:
    """Собрать одно имя: чередование согласной и гласной."""
    start_with_consonant = rng.random() < 0.6
    chars = []
    for i in range(length):
        use_consonant = (i % 2 == 0) == start_with_consonant
        chars.append(rng.choice(CONSONANTS if use_consonant else VOWELS))
    return "".join(chars)


def generate(
    length: int,
    count: int,
    rng: random.Random | None = None,
    exclude: set[str] | None = None,
) -> list[str]:
    """Вернуть count уникальных читабельных имён длины length.

    :param length: длина имени (5 или 6).
    :param count: сколько имён нужно.
    :param rng: генератор случайностей (для тестов можно передать свой).
    :param exclude: имена, которые уже проверяли — их не предлагаем.
    """
    if length < MIN_LENGTH:
        raise ValueError(f"Юзернейм в Telegram не короче {MIN_LENGTH} символов")
    if length > MAX_LENGTH:
        raise ValueError(f"Юзернейм в Telegram не длиннее {MAX_LENGTH} символов")
    if count <= 0:
        raise ValueError("Количество имён должно быть больше нуля")

    rng = rng or random.Random()
    exclude = exclude or set()
    names: list[str] = []
    seen: set[str] = set()
    # Страховка от зацикливания, если вариантов мало. С учётом уже
    # проверенных имён: их не предлагаем, но перебираем.
    limit = (count + len(exclude)) * 20 + count * 50
    attempts = 0
    while len(names) < count and attempts < limit:
        attempts += 1
        name = _make_name(length, rng)
        if name in exclude:
            continue
        if name not in seen:
            seen.add(name)
            names.append(name)
    return names