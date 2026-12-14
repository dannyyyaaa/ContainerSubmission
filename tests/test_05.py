"""Проверки нормализации и валидации номеров ISO 6346."""

from app.iso import expected_check_digit, normalize, validate


def test_valid_reference_number():
    r = validate("CSQU3054383")
    assert r.ok
    assert r.code is None
    assert r.normalized == "CSQU3054383"
    assert r.raw == "CSQU3054383"
    assert r.expected_digit == 3


def test_wrong_check_digit():
    r = validate("CSQU3054384")
    assert not r.ok
    assert r.code == "CHECK_DIGIT"
    assert r.expected_digit == 3


def test_normalize_spaces_hyphen_case():
    assert normalize(" csqu-3054 383 ") == "CSQU3054383"
    assert validate("csqu 3054-383").ok


def test_normalize_keeps_cyrillic():
    # Кириллическая «С» не должна маскироваться под латиницу.
    r = validate("СSQU3054383")
    assert not r.ok
    assert r.code == "FORMAT"


def test_empty_and_blank():
    for raw in ("", "   ", "- -"):
        r = validate(raw)
        assert not r.ok
        assert r.code == "EMPTY"
        assert r.expected_digit is None


def test_category_j_and_z():
    for raw in ("CSQJ3054383", "CSQZ3054383"):
        r = validate(raw)
        assert not r.ok
        assert r.code == "CATEGORY"
        assert r.expected_digit is not None
        # Без требования реестра J/Z с верной цифрой проходят формат.
        digits = raw[4:10]
        exp = expected_check_digit("CSQ" + raw[3] + digits)
        ok_r = validate("CSQ" + raw[3] + digits + str(exp), registry=False)
        assert ok_r.ok


def test_leading_zeros():
    r = validate("CSQU0000000")
    expected = expected_check_digit("CSQU0000000")
    assert r.expected_digit == expected
    assert r.ok == (expected == 0)


def test_remainder_ten_maps_to_zero():
    # Подбираем детерминированно номер, у которого сумма % 11 == 10.
    found = None
    for tail in range(100):
        prefix = f"CSQU3054{tail:02d}"
        total = 0
        for i, ch in enumerate(prefix):
            if ch.isdigit():
                v = int(ch)
            else:
                v = ord(ch) - ord("A") + 10
                for skip in (11, 22, 33):
                    if v >= skip:
                        v += 1
            total += v * (2**i)
        if total % 11 == 10:
            found = prefix
            break
    assert found is not None
    assert expected_check_digit(found) == 0
    r = validate(found + "0")
    assert r.ok
    assert r.expected_digit == 0


def test_format_errors_return_expected_digit_when_computable():
    # 11 символов, но буква в числовой части: цифру не считаем.
    r = validate("CSQU30543A3")
    assert not r.ok
    assert r.code == "FORMAT"
    assert r.expected_digit is None
    # Короткий номер.
    assert validate("CSQU305438").code == "FORMAT"
    # Длинный номер: первые 10 символов валидны — цифра считается.
    r = validate("CSQU30543833")
    assert r.code == "FORMAT"
    assert r.expected_digit == 3
