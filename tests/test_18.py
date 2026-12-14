"""Задача 18: профиль «Книга клиента» — шесть синтетических листов CONTRACT."""
import io
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import iso
from app.main import create_app
from tools.accounts import create_accounts

SECRET_NOTE = "Секретная заметка про клиента Иванова"
FILLER = "Служебная подпись судна Демо-1"


def make_number(prefix10: str) -> str:
    return prefix10 + str(iso.expected_check_digit(prefix10))


N1 = make_number("CSQU305438")  # CSQU3054383
N2 = make_number("MSCU123456")
N3 = make_number("TCLU765432")
N4 = make_number("MSKU000001")
N5 = make_number("BEAU246810")
N6 = make_number("GESU135791")
N7 = make_number("FCIU102938")
N8 = make_number("TRLU564738")
N9 = make_number("CAIU908172")
N_OUT = make_number("HLBU333444")


def book_xlsx() -> bytes:
    wb = Workbook()

    ws = wb.active
    ws.title = "БПК Репозиция"
    for _ in range(15):
        ws.append([FILLER])
    ws.append([None, "Тип размер", "КТК", "вес тары"])          # 16 шапка
    ws.append([None, "20DC", N1, 1500])                          # 17
    ws.append([])                                                # 18 пустая
    ws.append([None, "20DC", N2, 1500])                          # 19 блок цел
    ws.append([None, "Тип размер", "КТК", "вес тары"])          # 20 повтор шапки
    ws.append([None, "4НC1", N3, 1500])                          # 21 кириллическая Н
    ws.append([None, "Итого по судну"])                          # 22 служебная
    ws.append([None, None, "просто текст"])                      # 23 нестандартная
    ws.append([])                                                # 24
    ws.append([])                                                # 25 блок закрыт
    ws.append([None, "20DC", N_OUT, 1500])                       # 26 вне блока

    ws = wb.create_sheet("БИТ")
    ws.append([None, "Номер", "Сдача", "Терминал", "Забор", "Дни",
               "Загрузка", "ТН/ЦМР", "Комментарий"])
    ws.append([None, N1])                                        # 2 дубль БПК!C17
    ws.append([None, N4, None, None, None, None, None, None, SECRET_NOTE])

    ws = wb.create_sheet("Сроки репозиции")
    ws.append([None, "Сдача под реп", "Номер", "Сдача", "Дни"])
    ws.append([None, None, N5])

    ws = wb.create_sheet("Ремонты")
    ws.append(["Номер", "Дата", "Собственник", "Место", "Стоимость",
               "Повреждение", "Расход"])
    ws.append([N6, None, None, None, "около 12 000"])            # неоднозначная цена
    ws.append([N7, None, None, None, 12000])

    ws = wb.create_sheet("аренда из мск")
    ws.append([None, "Номер", "Тип", "Город", "Место", None, None, "Забор",
               None, None, None, None, "Дислокация", "Место возврата",
               "Возврат"])
    ws.append([None, N2, "40HC"])                                # конфликт типов
    ws.append([None, N8, "40HC", None, None, None, None, "=TODAY()"])

    ws = wb.create_sheet("аренда из КЛД")
    ws.append([None, "Номер", "Тип", "Место", None, "Забор", None, None, None,
               "Ставка", "Рейс", None, None, "Дислокация", "Место возврата",
               "Возврат"])
    ws.append([None, N9, "20DC"])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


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


def preview_book(client, csrf, data):
    return client.post(
        "/imports/preview",
        data={"csrf": csrf, "profile": "book"},
        files={"file": ("book.xlsx", data, "application/octet-stream")},
    )


def fetch_rows(db_path):
    conn = sqlite3.connect(str(db_path))
    rows = conn.execute(
        "SELECT sheet, row_no, raw_number, normalized, type, result, reason"
        " FROM import_rows ORDER BY sheet, row_no"
    ).fetchall()
    counts = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("containers", "events", "charges")
    }
    profile = conn.execute("SELECT profile FROM imports").fetchone()[0]
    conn.close()
    return rows, counts, profile


def test_book_candidates_duplicates_conflicts_reviews(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    response = preview_book(client, csrf, book_xlsx())
    assert response.status_code == 200
    html = response.text

    rows, counts, profile = fetch_rows(app.state.config["db_path"])
    assert profile == "book"

    by_coord = {(s, n): (res, reason, typ) for s, n, _r, _nm, typ, res, reason in rows}
    # кандидаты
    assert by_coord[("БПК Репозиция", 17)][0] == "OK"
    assert by_coord[("БИТ", 3)][0] == "OK"
    assert by_coord[("Сроки репозиции", 2)][0] == "OK"
    assert by_coord[("Ремонты", 3)][0] == "OK"
    assert by_coord[("аренда из мск", 3)][0] == "OK"  # формула в дате проигнорирована
    assert by_coord[("аренда из КЛД", 2)][0] == "OK"

    # одна пустая строка блок не оборвала: строка 19 разобрана
    assert ("БПК Репозиция", 19) in by_coord
    # строка 26 после двух пустых вне блока — не разобрана
    assert ("БПК Репозиция", 26) not in by_coord
    # служебная подпись не стала строкой результата
    assert ("БПК Репозиция", 22) not in by_coord

    # повтор номера на другом листе с координатой первого вхождения
    res, reason, _t = by_coord[("БИТ", 2)]
    assert res == "DUPLICATE"
    assert "БПК Репозиция!C17" in reason

    # конфликт типов 20DC / 40HC показан на обоих листах
    for coord in (("БПК Репозиция", 19), ("аренда из мск", 2)):
        res, reason, _t = by_coord[coord]
        assert res == "TYPE_CONFLICT"
        assert "20DC" in reason and "40HC" in reason

    # причины пропуска / проверки
    res, reason, _t = by_coord[("БПК Репозиция", 21)]
    assert res == "REVIEW" and "кириллиц" in reason.lower()
    res, reason, _t = by_coord[("БПК Репозиция", 23)]
    assert res == "REVIEW" and "нестандартн" in reason.lower()
    res, reason, _t = by_coord[("Ремонты", 2)]
    assert res == "REVIEW" and "цен" in reason.lower()

    # кандидаты, повторы, конфликты и причины видны на странице
    for needle in ("DUPLICATE", "TYPE_CONFLICT", "REVIEW",
                   "БПК Репозиция", "аренда из КЛД"):
        assert needle in html
    # события и начисления не созданы
    assert counts == {"containers": 0, "events": 0, "charges": 0}
    # у книги нет кнопки подтверждения
    assert "Подтвердить импорт" not in html


def test_book_notes_text_not_leaked(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    response = preview_book(client, csrf, book_xlsx())
    assert response.status_code == 200
    assert SECRET_NOTE not in response.text
    assert FILLER not in response.text

    conn = sqlite3.connect(str(app.state.config["db_path"]))
    stored = " ".join(
        str(cell)
        for row in conn.execute(
            "SELECT sheet, raw_number, normalized, type, result, reason"
            " FROM import_rows"
        )
        for cell in row
        if cell is not None
    )
    conn.close()
    assert SECRET_NOTE not in stored
    assert FILLER not in stored


def test_book_confirm_rejected_no_side_effects(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    html = preview_book(client, csrf, book_xlsx()).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))

    response = client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})
    assert response.status_code == 400
    _rows, counts, _profile = fetch_rows(app.state.config["db_path"])
    assert counts == {"containers": 0, "events": 0, "charges": 0}


def test_book_other_role_forbidden(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    client.post(
        "/login",
        data={"login": "manager", "password": passwords["manager"]},
        follow_redirects=False,
    )
    response = client.post(
        "/imports/preview",
        data={"csrf": "любой", "profile": "book"},
        files={"file": ("book.xlsx", book_xlsx(), "application/octet-stream")},
    )
    assert response.status_code == 403


def test_book_without_known_sheets_rejected(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    wb = Workbook()
    wb.active.title = "Прочее"
    wb.active.append(["Номер", N1])
    buf = io.BytesIO()
    wb.save(buf)
    response = preview_book(client, csrf, buf.getvalue())
    assert response.status_code == 400
    assert "профил" in response.text.lower()
