"""Дефекты Д2 и Д3 импорта: лимит колонок и строка 16 первой шапки БПК."""
import io

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import iso
from app.main import create_app
from tools.accounts import create_accounts


def make_number(prefix10: str) -> str:
    return prefix10 + str(iso.expected_check_digit(prefix10))


N1 = make_number("CSQU305438")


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


def preview(client, csrf, data, profile="registry"):
    return client.post(
        "/imports/preview",
        data={"csrf": csrf, "profile": profile},
        files={"file": ("file.xlsx", data, "application/octet-stream")},
    )


def to_bytes(wb) -> bytes:
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_registry_extra_column_rejected(tmp_path):
    """Реестр с данными в 11-й колонке отклоняется целиком."""
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    wb = Workbook()
    ws = wb.active
    ws.append(["Номер", "Тип"] + [None] * 9)
    ws.append([N1, "22G1"] + [None] * 8 + ["лишнее"])
    response = preview(client, csrf, to_bytes(wb))
    assert response.status_code == 400
    assert "слишком много колонок" in response.text.lower()


def test_book_extra_column_rejected(tmp_path):
    """Лист книги с данными за пределом 16 колонок пропускается с причиной."""
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    wb = Workbook()
    ws = wb.active
    ws.title = "БИТ"
    ws.append([None, "Номер", "Сдача", "Терминал", "Забор", "Дни",
               "Загрузка", "ТН/ЦМР", "Комментарий"])
    ws.append([None, N1] + [None] * 14 + ["лишнее"])  # 17-я колонка
    response = preview(client, csrf, to_bytes(wb), profile="book")
    assert response.status_code == 200
    assert "SKIP" in response.text
    assert "слишком много колонок" in response.text.lower()
    assert N1 not in response.text


def bpk_book(header_row: int) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "БПК Репозиция"
    for _ in range(header_row - 1):
        ws.append(["Служебная строка"])
    ws.append([None, "Тип размер", "КТК", "вес тары"])
    ws.append([None, "20DC", N1, 1500])
    return to_bytes(wb)


def test_bpk_first_header_not_on_row_16_skipped(tmp_path):
    """Первая шапка БПК в строке 1 — лист пропускается с причиной."""
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    response = preview(client, csrf, bpk_book(1), profile="book")
    assert response.status_code == 200
    assert "SKIP" in response.text
    assert "первая шапка не на строке 16" in response.text.lower()
    assert N1 not in response.text


def test_bpk_valid_book_accepted(tmp_path):
    """Верная книга с первой шапкой на строке 16 принимается как раньше."""
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    response = preview(client, csrf, bpk_book(16), profile="book")
    assert response.status_code == 200
    assert N1 in response.text
    assert "первая шапка не на строке 16" not in response.text.lower()
