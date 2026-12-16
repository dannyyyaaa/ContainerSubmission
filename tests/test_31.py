"""Автоопределение и импорт рабочей книги оборудования на синтетических данных."""
import io
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import imports, iso
from app.main import create_app
from tools.accounts import create_accounts

SECRET_NOTE = "Служебная заметка, которую нельзя сохранять"


def make_number(prefix10):
    return prefix10 + str(iso.expected_check_digit(prefix10))


N1 = make_number("CSQU305438")
N2 = make_number("MSCU123456")
N3 = make_number("TCLU765432")
N4 = make_number("MSKU000001")
N5 = make_number("BEAU246810")
N6 = make_number("GESU135791")
N7 = make_number("FCIU102938")
N8 = make_number("TRLU564738")
N9 = make_number("CAIU908172")
N_OUT = make_number("HLBU333444")


def equipment_xlsx():
    wb = Workbook()

    ws = wb.active
    ws.title = "аренда из мск, спб"
    header = [None] * 20
    header[1] = "номер контейнера"
    header[2] = "тип ктк"
    header[3] = "город забора"
    header[4] = "место выдачи / компания"
    header[7] = "дата забора с терминала аренды"
    header[12] = "текущая дислокация"
    header[13] = "место возврата ктк"
    header[14] = "дата возврата ктк"
    header[19] = "комментарий"
    ws.append(header)
    ws.append([None, N1, "40HC"] + [None] * 17)
    ws.append([None, N2, "20DC"] + [None] * 17)

    ws = wb.create_sheet("Сроки репозиции")
    ws.append(["тек дата", "дата сдачи под реп", "Номер ктк", "Дата сдачи", "кол во дней"])
    ws.append([None, None, N3])

    ws = wb.create_sheet("Ремонты")
    ws.append(["номер контейнера", "дата", "соб ктк", "место ремонта", "стоимость", "повреждение", "расход"])
    ws.append([N4, None, None, None, 12000])
    ws.append([N5, None, None, None, "около 12 000"])

    ws = wb.create_sheet("БПК Репозиция")
    for _ in range(15):
        ws.append([None])
    ws.append([None, "Тип размер", "КТК", "вес тары"])
    ws.append([None, "20DC", N6])
    ws.append([None, "40HC", N7])

    ws = wb.create_sheet("БИТ, ЮКОНТ, РОКОНОРД")
    ws.append(["№", "Номер ктк", "Дата сдачи", "Терминал сдачи", "Дата забора", "Кол-во дней", "Порожний / груж", "ТН/ЦМР", "комментарий"])
    ws.append([None, N8])
    ws.append([None, N1])

    ws = wb.create_sheet("аренда из КЛД")
    header = [None] * 16
    header[1] = "номер ктк"
    header[2] = "тип ктк"
    header[3] = "место выдачи"
    header[5] = "дата забора с терминала аренды"
    header[9] = "стоимость аренды руб./сутки с ндс"
    header[10] = "рейс отправления"
    header[13] = "текущая дислокация"
    header[14] = "место возврата ктк"
    header[15] = "дата возврата ктк"
    ws.append(header)
    ws.append([None, N9, "40HC"] + [None] * 13)

    ws = wb.create_sheet("Прочее")
    ws.append([SECRET_NOTE, N_OUT])

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def make_client(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
        follow_redirects=False,
    )
    html = client.get("/import").text
    csrf = html.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    return app, client, csrf, html


def test_auto_detects_equipment_headers_duplicates_and_extra_columns():
    profile, rows = imports.parse_auto(equipment_xlsx())
    assert profile == imports.PROFILE_EQUIPMENT
    results = [r.result for r in rows]
    assert results.count("OK") == 8
    assert results.count("DUPLICATE") == 1
    assert results.count("REVIEW") == 1
    assert results.count("SKIP") == 1

    by_coord = {(r.sheet, r.row_no): r for r in rows}
    assert by_coord[("аренда из мск, спб", 2)].normalized == N1
    assert by_coord[("Сроки репозиции", 2)].normalized == N3
    assert by_coord[("БИТ, ЮКОНТ, РОКОНОРД", 2)].normalized == N8
    assert "аренда из мск, спб!B2" in by_coord[("БИТ, ЮКОНТ, РОКОНОРД", 3)].reason
    assert by_coord[("Ремонты", 3)].result == "REVIEW"
    assert by_coord[("Прочее", 1)].raw == ""


def test_equipment_preview_confirm_and_notes_not_stored(tmp_path):
    app, client, csrf, import_html = make_client(tmp_path)
    assert 'value="auto" selected' in import_html
    assert "Книга оборудования" in import_html

    response = client.post(
        "/imports/preview",
        data={"csrf": csrf, "profile": "auto"},
        files={"file": ("equipment.xlsx", equipment_xlsx(), "application/octet-stream")},
    )
    assert response.status_code == 200
    assert SECRET_NOTE not in response.text
    import_id = int(re.search(r"импорта №(\d+)", response.text).group(1))

    conn = sqlite3.connect(str(app.state.config["db_path"]))
    assert conn.execute("SELECT profile FROM imports").fetchone()[0] == "equipment"
    assert conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0] == 0
    stored = " ".join(
        str(cell)
        for row in conn.execute("SELECT sheet, raw_number, normalized, type, result, reason FROM import_rows")
        for cell in row
        if cell is not None
    )
    conn.close()
    assert SECRET_NOTE not in stored

    response = client.post(
        f"/imports/{import_id}/confirm",
        data={"csrf": csrf},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "created=8" in response.headers["location"]

    conn = sqlite3.connect(str(app.state.config["db_path"]))
    assert conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0] == 8
    assert conn.execute("SELECT COUNT(*) FROM events").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM charges").fetchone()[0] == 0
    conn.close()

    response = client.post(
        f"/imports/{import_id}/confirm",
        data={"csrf": csrf},
        follow_redirects=False,
    )
    assert "created=0" in response.headers["location"]


def test_auto_detects_registry():
    data = imports.sample_registry_bytes()
    assert imports.detect_profile(data) == imports.PROFILE_REGISTRY
    profile, rows = imports.parse_auto(data)
    assert profile == imports.PROFILE_REGISTRY
    assert len(rows) == 10


def test_auto_rejects_unknown_workbook():
    wb = Workbook()
    wb.active.title = "Прочее"
    wb.active.append(["Код"])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(imports.ImportError400, match="Неверная шапка"):
        imports.detect_profile(buf.getvalue())
