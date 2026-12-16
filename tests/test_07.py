"""Задача 07: POST /imports/preview — предпросмотр реестра XLSX."""
import io
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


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


def wrong_header_xlsx() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["Код", "Тип"])
    ws.append(["CSQU3054383", "22G1"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def preview(client, csrf, filename, data):
    return client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": (filename, data, "application/octet-stream")},
    )


def test_reference_8_1_1(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    response = preview(client, csrf, "demo.xlsx", data)
    assert response.status_code == 200
    html = response.text
    assert "Предпросмотр импорта" in html

    conn = sqlite3.connect(str(app.state.config["db_path"]))
    rows = conn.execute(
        "SELECT sheet, row_no, raw_number, normalized, result, reason"
        " FROM import_rows ORDER BY sheet, row_no"
    ).fetchall()
    containers = conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0]
    conn.close()

    # до подтверждения парк пуст
    assert containers == 0
    results = [r[4] for r in rows]
    assert results.count("OK") == 8
    assert results.count("CHECK_DIGIT") == 1
    assert results.count("DUPLICATE") == 1

    expected = json.loads((ROOT / "fixtures" / "expected.json").read_text(encoding="utf8"))
    for sheet, row_no, raw, norm, result, reason in rows:
        assert expected[str(row_no)] == result
        if result == "CHECK_DIGIT":
            assert norm.startswith("CSQU305438")
            assert "контрольн" in reason.lower()
        if result == "DUPLICATE":
            # причина содержит первую координату дубля
            assert "!A" in reason
            assert reason.rsplit("!A", 1)[1].isdigit()

    # ожидаемая цифра видна на странице (CSQU3054384 → ожидается 3)
    assert '<td data-label="Ожидаемая цифра">3</td>' in html
    assert "!A" in html  # координата дубля показана


def test_broken_file_rejected(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    response = preview(client, csrf, "broken.xlsx", b"not a zip at all" * 100)
    assert response.status_code == 400


def test_not_xlsx_extension_rejected(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    assert preview(client, csrf, "demo.xlsm", data).status_code == 400
    assert preview(client, csrf, "demo.xls", data).status_code == 400


def test_too_big_file_rejected(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    big = b"\x00" * (5 * 1024 * 1024 + 1)
    assert preview(client, csrf, "big.xlsx", big).status_code == 400


def test_wrong_header_rejected(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    response = preview(client, csrf, "bad_header.xlsx", wrong_header_xlsx())
    assert response.status_code == 400
    assert "шапк" in response.text.lower()


def test_other_role_forbidden(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    client.post(
        "/login",
        data={"login": "manager", "password": passwords["manager"]},
        follow_redirects=False,
    )
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    response = preview(client, "любой", "demo.xlsx", data)
    assert response.status_code == 403


def test_wrong_csrf_rejected(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    login(client, "dispatcher", passwords["dispatcher"])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    response = preview(client, "поддельный", "demo.xlsx", data)
    assert response.status_code == 403


def test_import_saved_in_db(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    assert preview(client, csrf, "demo.xlsx", data).status_code == 200
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    imp = conn.execute(
        "SELECT sha256, profile, state FROM imports"
    ).fetchall()
    rows_count = conn.execute("SELECT COUNT(*) FROM import_rows").fetchone()[0]
    conn.close()
    assert len(imp) == 1
    assert imp[0][1] == "registry"
    assert imp[0][2] == "preview"
    assert len(imp[0][0]) == 64
    assert rows_count == 10
