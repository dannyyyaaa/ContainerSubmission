"""Нормализация и проверка номеров контейнеров по ISO 6346."""

import re
from dataclasses import dataclass
from typing import Optional

_FORMAT = re.compile(r"[A-Z]{3}[UJZ][0-9]{7}")


@dataclass
class Validation:
    raw: str
    normalized: str
    ok: bool
    code: Optional[str]  # EMPTY, FORMAT, CATEGORY, CHECK_DIGIT
    expected_digit: Optional[int]


def normalize(raw: str) -> str:
    """Убрать пробелы и ASCII-дефис, ASCII-буквы в верхний регистр."""
    out = []
    for ch in raw:
        if ch == " " or ch == "-":
            continue
        if "a" <= ch <= "z":
            out.append(chr(ord(ch) - 32))
        else:
            out.append(ch)
    return "".join(out)


def _value(ch: str) -> int:
    """A..Z = 10..38 без 11, 22, 33; цифры — как есть."""
    if ch.isdigit():
        return int(ch)
    v = ord(ch) - ord("A") + 10
    for skip in (11, 22, 33):
        if v >= skip:
            v += 1
    return v


def expected_check_digit(normalized: str) -> int:
    """Контрольная цифра первых 10 символов: сумма value*2**i, %11, %10."""
    total = sum(_value(ch) * (2**i) for i, ch in enumerate(normalized[:10]))
    return (total % 11) % 10


def validate(raw: str, registry: bool = True) -> Validation:
    """Проверить номер; registry=True — принимать только категорию U."""
    normalized = normalize(raw)
    expected: Optional[int] = None

    if not normalized:
        return Validation(raw, normalized, False, "EMPTY", None)

    if not _FORMAT.fullmatch(normalized):
        # Ожидаемую цифру считаем, если первые 10 символов допустимы.
        if len(normalized) >= 10 and re.fullmatch(r"[A-Z]{3}[UJZ][0-9]{6}", normalized[:10]):
            expected = expected_check_digit(normalized)
        return Validation(raw, normalized, False, "FORMAT", expected)

    expected = expected_check_digit(normalized)

    if registry and normalized[3] != "U":
        return Validation(raw, normalized, False, "CATEGORY", expected)

    if int(normalized[10]) != expected:
        return Validation(raw, normalized, False, "CHECK_DIGIT", expected)

    return Validation(raw, normalized, True, None, expected)
