# -*- coding: utf-8 -*-
"""Тесты генератора имён."""

import random

import pytest

from app.generator import CONSONANTS, VOWELS, generate


@pytest.mark.parametrize("length", [5, 6])
def test_length_and_letters_only(length):
    """Имена нужной длины и только из букв."""
    names = generate(length, 20, rng=random.Random(1))
    assert len(names) == 20
    for name in names:
        assert len(name) == length
        assert set(name) <= set(CONSONANTS + VOWELS)


def test_unique():
    """В пачке нет повторений."""
    names = generate(5, 50, rng=random.Random(42))
    assert len(set(names)) == len(names)


def test_readable_no_three_in_a_row():
    """Нет трёх согласных или трёх гласных подряд."""
    names = generate(6, 200, rng=random.Random(7))
    for name in names:
        for i in range(len(name) - 2):
            triple = name[i : i + 3]
            assert not all(ch in CONSONANTS for ch in triple)
            assert not all(ch in VOWELS for ch in triple)


def test_too_short():
    """Слишком короткое имя — ошибка."""
    with pytest.raises(ValueError):
        generate(4, 5)


def test_bad_count():
    """Нулевое количество — ошибка."""
    with pytest.raises(ValueError):
        generate(5, 0)