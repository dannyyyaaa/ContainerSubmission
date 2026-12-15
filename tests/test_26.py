"""Дефекты Д4 и Д7: корректные номера в offline.html и кнопка
«Попробовать на примере» на странице импорта."""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts

OFFLINE = Path(__file__).resolve().parents[1] / "docs" / "offline.html"

# Независимая реализация ISO 6346 (без импорта валидатора приложения).
_LETTER_VALUES = {}
_v = 10
for _ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
    if _v in (11, 22, 33):
        _v += 1
    _LETTER_VALUES[_ch] = _v
    _v += 1


def iso_value(ch: str) -> int:
    return int(ch) if ch.isdigit() else _LETTER_VALUES[ch]


def iso_check_digit(first10: str) -> int:
    total = sum(iso_value(c) * (2**i) for i, c in enumerate(first10))
    return (total % 11) % 10


ROW_RE = re.compile(
    r"<tr><td>(\d+)</td><td>([A-Z0-9 ]{11,})</td><td>([A-Z0-9]{11})</td>"
    r"<td>([^<]*)</td><td>([^<]*)</td><td>(\d+)</td></tr>"
)


def offline_rows():
    html = OFFLINE.read_text(encoding="utf-8")
    assert "ACCEPTED" not in html
    assert "CHECK_DIGIT" not in html
    return ROW_RE.findall(html)


def test_offline_accepted_numbers_valid_iso6346():
    """Все номера, показанные как принятые, валидны по ISO 6346."""
    rows = offline_rows()
    accepted = [(n, d) for _no, _raw, n, res, _r, d in rows if res == "Принято"]
    assert accepted, "в offline.html нет принятых номеров"
    for number, shown_digit in accepted:
        assert re.fullmatch(r"[A-Z]{3}[UJZ][0-9]{7}", number), number
        expected = iso_check_digit(number[:10])
        assert int(number[10]) == expected, f"{number}: цифра {number[10]} != {expected}"
        assert int(shown_digit) == expected


def test_offline_check_digit_row_shows_expected_digit():
    """Ошибочная строка показывает независимо вычисленную ожидаемую цифру."""
    rows = offline_rows()
    bad = [r for r in rows if r[3] == "Ошибка контрольной цифры"]
    assert len(bad) == 1
    _no, _raw, number, _res, _reason, shown_digit = bad[0]
    expected = iso_check_digit(number[:10])
    assert int(number[10]) != expected
    assert int(shown_digit) == expected


def make_client(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    return app, passwords, client


def login(client, role, password):
    client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )
    html = client.get("/import").text
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def test_import_page_has_sample_button(tmp_path):
    """На странице импорта есть кнопка «Попробовать на примере»."""
    _app, passwords, client = make_client(tmp_path)
    login(client, "dispatcher", passwords["dispatcher"])
    html = client.get("/import").text
    assert "Попробовать на примере" in html
    assert 'action="/imports/sample"' in html


def test_sample_preview_8_1_1(tmp_path):
    """Пример из памяти даёт 8 принятых, 1 ошибку цифры, 1 дубль."""
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    response = client.post("/imports/sample", data={"csrf": csrf})
    assert response.status_code == 200
    html = response.text
    assert "Предпросмотр импорта" in html
    assert 'class="row-ok"' in html
    assert html.count('class="row-ok"') == 8
    assert html.count('class="row-check_digit"') == 1
    assert html.count('class="row-duplicate"') == 1
    # до подтверждения парк пуст
    import sqlite3
    conn = sqlite3.connect(tmp_path / "data" / "demo.db")
    try:
        assert conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0] == 0
    finally:
        conn.close()


def test_sample_forbidden_for_other_role(tmp_path):
    """Менеджер получает отказ с понятным русским текстом."""
    _app, passwords, client = make_client(tmp_path)
    client.post(
        "/login",
        data={"login": "manager", "password": passwords["manager"]},
        follow_redirects=False,
    )
    response = client.post("/imports/sample", data={"csrf": "whatever"})
    assert response.status_code == 403
    assert "импорт реестра" in response.text
    assert "диспетчер" in response.text.lower()
