"""Задача 06: независимая проверка эталонных фикстур.

Контрольная цифра здесь считается заново по ISO 6346, без импорта
кода приложения (app.iso) и генератора (tools.sample).
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "fixtures"


def iso_check_digit(first_ten: str) -> int:
    """Независимая реализация ISO 6346 для первых 10 символов."""
    letter_values = {}
    v = 10
    for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        if v % 11 == 0:
            v += 1
        letter_values[ch] = v
        v += 1
    total = 0
    for i, ch in enumerate(first_ten):
        value = letter_values[ch] if ch.isalpha() else int(ch)
        total += value * (2 ** i)
    return total % 11 % 10


def independent_status(number: str) -> str:
    """Норма: убрать пробелы и дефисы, upper. Только формат и цифра."""
    norm = re.sub(r"[\s-]+", "", number).upper()
    if not re.fullmatch(r"[A-Z]{3}U[0-9]{7}", norm):
        return "FORMAT"
    return "OK" if iso_check_digit(norm[:10]) == int(norm[10]) else "CHECK_DIGIT"


def read_column_a(path: Path):
    wb = load_workbook(path, read_only=True)
    ws = wb.active
    rows = [str(r[0].value) for r in ws.iter_rows(min_row=2, max_col=1) if r[0].value is not None]
    wb.close()
    return rows


@pytest.fixture(scope="module", autouse=True)
def generate():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def test_demo_composition_10_8_1_1():
    rows = read_column_a(FIXTURES / "demo.xlsx")
    assert len(rows) == 10
    statuses = []
    seen = {}
    for i, raw in enumerate(rows, start=2):
        norm = re.sub(r"[\s-]+", "", raw).upper()
        st = independent_status(raw)
        if st == "OK" and norm in seen:
            st = "DUPLICATE"
        seen.setdefault(norm, i)
        statuses.append(st)
    assert statuses.count("OK") == 8
    assert statuses.count("CHECK_DIGIT") == 1
    assert statuses.count("DUPLICATE") == 1


def test_expected_json_matches_independent_check():
    expected = json.loads((FIXTURES / "expected.json").read_text(encoding="utf8"))
    assert sorted(map(int, expected)) == list(range(2, 12))
    assert list(expected.values()).count("OK") == 8
    assert list(expected.values()).count("CHECK_DIGIT") == 1
    assert list(expected.values()).count("DUPLICATE") == 1
    rows = read_column_a(FIXTURES / "demo.xlsx")
    seen = {}
    for i, raw in enumerate(rows, start=2):
        norm = re.sub(r"[\s-]+", "", raw).upper()
        st = independent_status(raw)
        if st == "OK" and norm in seen:
            st = "DUPLICATE"
        seen.setdefault(norm, i)
        assert expected[str(i)] == st, f"строка {i}: эталон {expected[str(i)]}, пересчёт {st}"


def test_known_numbers():
    assert independent_status("CSQU3054383") == "OK"
    assert independent_status("CSQU3054384") == "CHECK_DIGIT"
    assert independent_status("csqu 305438-3") == "OK"  # нормализуется к принятому


def test_large_1000_unique():
    rows = read_column_a(FIXTURES / "large.xlsx")
    assert len(rows) == 1000
    norms = [re.sub(r"[\s-]+", "", r).upper() for r in rows]
    assert len(set(norms)) == 1000
    assert all(independent_status(r) == "OK" for r in rows)


def test_generation_reproducible():
    before_json = (FIXTURES / "expected.json").read_bytes()
    before_demo = read_column_a(FIXTURES / "demo.xlsx")
    before_large = read_column_a(FIXTURES / "large.xlsx")
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)
    assert (FIXTURES / "expected.json").read_bytes() == before_json
    # XLSX содержит дату создания в метаданных; сравниваем содержимое ячеек
    assert read_column_a(FIXTURES / "demo.xlsx") == before_demo
    assert read_column_a(FIXTURES / "large.xlsx") == before_large


def test_xlsx_git_ignored():
    if not (ROOT / ".git").exists():
        rules = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
        assert "*.xlsx" in rules
        return
    out = subprocess.run(
        ["git", "check-ignore", "fixtures/demo.xlsx", "fixtures/large.xlsx"],
        cwd=ROOT, capture_output=True, text=True,
    )
    assert out.returncode == 0
    assert "fixtures/demo.xlsx" in out.stdout
    assert "fixtures/large.xlsx" in out.stdout
