"""Сравнение ответов. Под конкретное ТЗ меняется ЗДЕСЬ (или подставляется свой checker)."""
from __future__ import annotations


def tokens_equal(expected: str, actual: str) -> bool:
    return expected.split() == actual.split()


def exact_equal(expected: str, actual: str) -> bool:
    return expected.rstrip() == actual.rstrip()


def floats_close(expected: str, actual: str, eps: float = 1e-6) -> bool:
    a, b = expected.split(), actual.split()
    if len(a) != len(b):
        return False
    for x, y in zip(a, b):
        try:
            fx, fy = float(x), float(y)
        except ValueError:
            if x != y:
                return False
            continue
        if abs(fx - fy) > eps * max(1.0, abs(fx)):
            return False
    return True


CHECKERS = {"tokens": tokens_equal, "exact": exact_equal, "float": floats_close}


def compare(expected: str, actual: str, mode: str = "tokens") -> bool:
    return CHECKERS.get(mode, tokens_equal)(expected, actual)
