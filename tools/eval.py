"""Задача 19: прогон эталона через систему и сравнение с простым regex-подходом.

Система проверяется через реальный маршрут ``POST /imports/preview``
(TestClient, вход диспетчером, CSRF) без прямой записи в БД; результаты
строк читаются из ``import_rows``. Regex-подход только проверяет формат
номера — без контрольной цифры и без обнаружения дублей.

Использование:
    python -m tools.eval            — прогон demo-набора и набора 1000, полный docs/eval.md
    python -m tools.eval --large    — отдельный прогон набора из 1000 номеров (без записи)
"""
import argparse
import json
import re
import sqlite3
import tempfile
import time
from pathlib import Path

from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
REPORT_PATH = ROOT / "docs" / "eval.md"

SETS = {
    "demo": {
        "xlsx": ROOT / "fixtures" / "demo.xlsx",
        "expected": ROOT / "fixtures" / "expected.json",
        "size": 10,
        "title": "Эталон demo (10 строк: 8 OK, 1 CHECK_DIGIT, 1 DUPLICATE)",
    },
    "large": {
        "xlsx": ROOT / "fixtures" / "large.xlsx",
        "expected": None,  # все 1000 номеров корректны (генератор tools/sample.py)
        "size": 1000,
        "title": "Набор из 1000 уникальных номеров (прогон отдельно)",
    },
}

NUMBER_RE = re.compile(r"[A-Z]{3}[UJZ][0-9]{7}")


def read_column_a(xlsx_path: Path) -> dict:
    """Сырой столбец A со 2-й строки, потоковое чтение."""
    wb = load_workbook(
        str(xlsx_path), read_only=True, data_only=False, keep_links=False
    )
    try:
        out = {}
        for idx, row in enumerate(
            wb.active.iter_rows(min_row=2, max_col=1), start=2
        ):
            value = row[0].value
            if value is not None:
                out[idx] = str(value).strip()
        return out
    finally:
        wb.close()


def system_results(xlsx_path: Path, data_dir) -> tuple:
    """Прогон файла через приложение: вход, CSRF, реальный предпросмотр."""
    started = time.perf_counter()
    app = create_app({"env": "test", "data_dir": Path(data_dir)})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
        follow_redirects=False,
    )
    html = client.get("/import").text
    csrf = html.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    response = client.post(
        "/imports/preview",
        data={"csrf": csrf, "profile": "registry"},
        files={
            "file": (
                xlsx_path.name,
                xlsx_path.read_bytes(),
                "application/octet-stream",
            )
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text[:500]
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    rows = {
        r[0]: r[1]
        for r in conn.execute("SELECT row_no, result FROM import_rows")
    }
    conn.close()
    return rows, time.perf_counter() - started


def regex_results(xlsx_path: Path) -> tuple:
    """Простой подход: только формат regex, без checksum и дублей."""
    started = time.perf_counter()
    out = {}
    for row_no, raw in read_column_a(xlsx_path).items():
        norm = raw.replace(" ", "").replace("-", "").upper()
        out[row_no] = "OK" if NUMBER_RE.fullmatch(norm) else "FORMAT"
    return out, time.perf_counter() - started


def expected_for(name: str) -> dict:
    info = SETS[name]
    if info["expected"] is not None:
        raw = json.loads(info["expected"].read_text(encoding="utf8"))
        return {int(k): v for k, v in raw.items()}
    return {i: "OK" for i in range(2, info["size"] + 2)}


def compare(expected: dict, actual: dict) -> dict:
    """Точность и ошибки: тихая — принято как OK при эталоне-отказе;
    явная — строка помечена, но код не совпал с эталоном."""
    correct = silent = explicit = 0
    details = []
    for row_no in sorted(expected):
        want = expected[row_no]
        got = actual.get(row_no, "MISSING")
        if got == want:
            correct += 1
        elif got == "OK":
            silent += 1
            details.append((row_no, want, got, "тихая"))
        else:
            explicit += 1
            details.append((row_no, want, got, "явная"))
    total = len(expected)
    return {
        "total": total,
        "correct": correct,
        "accuracy": correct / total if total else 0.0,
        "silent": silent,
        "explicit": explicit,
        "details": details,
    }


def evaluate(name: str, data_dir) -> dict:
    """Полный прогон набора: система и regex-база на одних данных."""
    info = SETS[name]
    expected = expected_for(name)
    system, system_time = system_results(info["xlsx"], data_dir)
    baseline, baseline_time = regex_results(info["xlsx"])
    return {
        "name": name,
        "title": info["title"],
        "size": info["size"],
        "system": compare(expected, system),
        "baseline": compare(expected, baseline),
        "system_time": system_time,
        "baseline_time": baseline_time,
    }


def format_table(rep: dict) -> str:
    """Строки таблицы метрик для консоли и отчёта."""
    rows = [
        "| Подход | Точность | Верно | Тихие | Явные | Время, с |",
        "|---|---|---|---|---|---|",
    ]
    for label, key, tkey in (
        ("Система (ISO + дубли)", "system", "system_time"),
        ("Простой regex", "baseline", "baseline_time"),
    ):
        m = rep[key]
        rows.append(
            f"| {label} | {m['accuracy']:.2%} | {m['correct']}/{m['total']}"
            f" | {m['silent']} | {m['explicit']} | {rep[tkey]:.3f} |"
        )
    return "\n".join(rows)


def build_report(demo: dict, large: dict | None) -> str:
    parts = [
        "# Проверка качества импорта (задача 19)",
        "",
        "Сравнение результатов предпросмотра импорта с эталоном"
        " `fixtures/expected.json` и с простым regex-подходом"
        " (только формат, без контрольной цифры и без дублей)."
        " Система прогоняется через TestClient, реальные формы, CSRF и роли"
        " без прямой записи в БД. Токены приложения неприменимы:"
        " LLM не используется, вызовов модели нет.",
        "",
        "## Термины",
        "",
        "- Точность — доля строк, где код результата совпал с эталоном.",
        "- Тихая ошибка — строка принята как OK, хотя эталон требует отказа.",
        "- Явная ошибка — строка помечена ошибкой, но код не совпал с эталоном.",
        "",
        f"## {demo['title']}",
        "",
        f"Размер набора: {demo['size']} строк.",
        "",
        format_table(demo),
    ]
    if demo["baseline"]["details"]:
        parts += [
            "",
            "Тихие ошибки regex-подхода (принял как OK):",
            "",
        ]
        for row_no, want, got, _kind in demo["baseline"]["details"]:
            parts.append(f"- строка {row_no}: эталон {want}, regex выдал {got}")
    if large is not None:
        parts += [
            "",
            f"## {large['title']}",
            "",
            f"Размер набора: {large['size']} строк. Измерен отдельным прогоном.",
            "",
            format_table(large),
            "",
            "Все номера набора корректны по генератору `tools/sample.py`,"
            " поэтому оба подхода без ошибок; время системы включает вход,"
            " CSRF и сохранение пакета в БД.",
        ]
    parts += [
        "",
        "Воспроизведение: `python -m tools.eval` и `python -m tools.eval --large`"
        " после `python tools/sample.py`.",
        "",
    ]
    return "\n".join(parts)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--large",
        action="store_true",
        help="прогнать только набор из 1000 номеров (отдельно от demo)",
    )
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="eval-") as tmp:
        if args.large:
            rep = evaluate("large", Path(tmp) / "large")
            print(rep["title"])
            print(format_table(rep))
        else:
            demo = evaluate("demo", Path(tmp) / "demo")
            print(demo["title"])
            print(format_table(demo))
            large = evaluate("large", Path(tmp) / "large")
            print(large["title"])
            print(format_table(large))
            REPORT_PATH.parent.mkdir(exist_ok=True)
            REPORT_PATH.write_text(
                build_report(demo, large), encoding="utf8"
            )
            print(f"Отчёт сохранён: {REPORT_PATH}")


if __name__ == "__main__":
    main()
