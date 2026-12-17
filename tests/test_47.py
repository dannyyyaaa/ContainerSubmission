"""Регрессии полной ревизии: срезы, replay, JSON и безопасный экспорт."""
import csv
import io
import sqlite3

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app import db, diadoc, events, exports, iso
from app.main import create_app
from test_11 import issue, setup_assigned
from test_15 import accountant_client, charge_id, payload, post_invoice, setup_charge
from tools.accounts import create_accounts


def test_board_and_registry_export_exclude_containers_created_after_slice(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
    )
    first = "CSQU3054383"
    base = "ABCU000001"
    second = base + str(iso.expected_check_digit(base))
    conn = db.connect(app.state.config["db_path"])
    with db.operation(conn):
        conn.execute(
            "INSERT INTO containers (number, type, created_at) VALUES (?, '40HC', ?)",
            (first, "2026-12-01T00:00:00Z"),
        )
        conn.execute(
            "INSERT INTO containers (number, type, created_at) VALUES (?, '40HC', ?)",
            (second, "2026-12-03T00:00:00Z"),
        )
    conn.close()
    params = {"as_of": "2026-12-02T00:00"}

    board = client.get("/", params=params)
    assert board.status_code == 200
    assert board.text.count('class="mono number-link"') == 1
    assert first in board.text
    assert second not in board.text

    exported = client.get(
        "/export/registry", params={**params, "format": "csv"}
    )
    text = exported.content.decode("utf-8-sig")
    assert first in text
    assert second not in text


def test_issue_replay_rejects_changed_expected_date(tmp_path):
    app, _passwords, client, csrf = setup_assigned(tmp_path)
    first = issue(
        client, csrf, key="t47-issue-date", expected_date="2026-12-05"
    )
    assert first.status_code == 303
    repeated = issue(
        client, csrf, key="t47-issue-date", expected_date="2026-12-05"
    )
    assert repeated.status_code == 303

    changed = issue(
        client, csrf, key="t47-issue-date", expected_date="2026-12-06"
    )
    assert changed.status_code == 409
    assert "ключ" in changed.text.lower()

    conn = sqlite3.connect(str(app.state.config["db_path"]))
    try:
        assert conn.execute(
            "SELECT COUNT(*) FROM events WHERE kind = 'ISSUED'"
        ).fetchone()[0] == 1
        assert conn.execute(
            "SELECT expected_date FROM rent_expectations"
        ).fetchone()[0] == "2026-12-05"
    finally:
        conn.close()


def test_event_replay_rejects_changed_reason(tmp_path):
    path = tmp_path / "events.db"
    db.init_db(path)
    conn = db.connect(path)
    try:
        with db.operation(conn):
            actor = conn.execute(
                "INSERT INTO users (login, password_hash, role) VALUES ('u', 'x', 'dispatcher')"
            ).lastrowid
            container = conn.execute(
                "INSERT INTO containers (number, type, created_at)"
                " VALUES ('CSQU3054383', '40HC', '2026-12-01T00:00:00Z')"
            ).lastrowid
            data = {"location": "Терминал", "load": "empty", "condition": "ok"}
            events.append(
                conn, container, "ARRIVED", "2026-12-01T05:00:00Z", actor,
                data, reason="первичная причина", request_key="t47-reason",
            )
            with pytest.raises(events.KeyConflictError):
                events.append(
                    conn, container, "ARRIVED", "2026-12-01T05:00:00Z", actor,
                    data, reason="другая причина", request_key="t47-reason",
                )
    finally:
        conn.close()


def test_fresh_json_requires_actual_integer_fields(tmp_path):
    app, passwords = setup_charge(tmp_path, key="t47-json")
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    invalid_bodies = (
        payload(cid) | {"amount_kop": 450000.0},
        payload(cid) | {"amount_kop": "450000"},
        payload(cid) | {"charge_id": float(cid)},
        payload(cid) | {"charge_id": True},
    )
    for index, body in enumerate(invalid_bodies):
        response = post_invoice(client, csrf, f"t47-json-{index}", body)
        assert response.status_code == 400, response.text


def test_diadoc_json_requires_actual_integer_amount(monkeypatch):
    document = {
        "doc_key": "charge:1:act",
        "number": "АКТ-А-1",
        "container": "CSQU3054383",
        "counterparty": "Синтетический клиент",
        "amount_kop": 450000,
        "kind": "rent_act",
    }
    monkeypatch.setattr(
        diadoc.documents, "get_document", lambda _conn, _key: document
    )
    for invalid in (450000.0, "450000", True):
        body = diadoc.document_payload(document) | {"amount_kop": invalid}
        with pytest.raises(diadoc.DiadocError):
            diadoc.check_body(None, body)


def test_exports_neutralize_spreadsheet_formulas():
    dangerous = ["=1+1", "+2+2", "-3+3", "@SUM(A1:A2)", "  =1+1"]
    content = exports.csv_bytes(
        ["Значение"], [[value] for value in dangerous] + [["обычный текст"]]
    )
    rows = list(csv.reader(io.StringIO(content.decode("utf-8-sig")), delimiter=";"))
    assert [row[0] for row in rows[1:-1]] == ["'" + value for value in dangerous]
    assert rows[-1] == ["обычный текст"]

    content = exports.xlsx_bytes([
        ("Лист", ["Значение"], [[value] for value in dangerous])
    ])
    workbook = load_workbook(io.BytesIO(content), data_only=False)
    try:
        cells = list(workbook.active.iter_rows(min_row=2, max_col=1))
        assert [row[0].value for row in cells] == ["'" + value for value in dangerous]
        assert all(row[0].data_type != "f" for row in cells)
    finally:
        workbook.close()
