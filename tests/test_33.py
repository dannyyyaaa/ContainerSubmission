"""Вычисляемые документы, локальный Диадок и реестр интеграций."""
import sqlite3

import httpx
from fastapi.testclient import TestClient

from app import db, diadoc, documents, integrations
from app.main import create_app
from test_14 import NUMBER, post_repair, setup_damaged, start_ok
from test_15 import accountant_client, login


def setup_documents(tmp_path, key="t33", contractor="ДемоСервис"):
    app, passwords, terminal, csrf_t = setup_damaged(tmp_path, key=key)
    start_ok(terminal, csrf_t, key=f"{key}-start")
    if contractor != "ДемоСервис":
        return app, passwords, terminal, csrf_t
    response = post_repair(
        terminal, csrf_t, "finish", f"{key}-finish", "2026-12-05T11:00", cost="3200.00"
    )
    assert response.status_code == 303, response.text
    return app, passwords, terminal, csrf_t


def all_documents(app):
    conn = db.connect(app.state.config["db_path"])
    try:
        return documents.list_documents(conn)
    finally:
        conn.close()


def exchange_rows(app):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM edo_exchanges").fetchall()
    conn.close()
    return rows


def send(client, csrf, doc_key, action="send"):
    return client.post(
        f"/documents/{doc_key}/{action}", data={"csrf": csrf}, follow_redirects=False
    )


def post_mock(client, csrf, key, body):
    return client.post(
        "/mock/diadoc/documents", json=body,
        headers={"Idempotency-Key": key, "X-CSRF-Token": csrf},
    )


def test_document_projection_counts_numbers_amounts_and_card(tmp_path):
    app, passwords, _terminal, _csrf = setup_documents(tmp_path)
    items = all_documents(app)
    assert len(items) == 3
    assert [item["kind"] for item in items] == ["rent_act", "invoice", "repair_act"]
    assert [item["amount_kop"] for item in items] == [450000, 450000, 320000]
    assert items[0]["number"] == "АКТ-А-1"
    assert items[2]["number"] == "АКТ-Р-1"
    assert items[1]["number"] is None
    assert all(item["status"] == "not_sent" for item in items)
    manager = TestClient(app)
    login(manager, "manager", passwords["manager"])
    html = manager.get("/documents").text
    assert "4 500,00" in html and "3 200,00" in html
    assert "АКТ-А-1" in html and "АКТ-Р-1" in html
    assert "Отправить в Диадок" not in html
    card = manager.get(f"/containers/{NUMBER}").text
    assert "АКТ-А-1" in card and "АКТ-Р-1" in card and "Не отправлен" in card


def test_mock_contract_201_200_409_404_and_signed(tmp_path):
    app, passwords, _terminal, _csrf = setup_documents(tmp_path, key="t33-contract")
    client, csrf = accountant_client(app, passwords)
    body = diadoc.document_payload(all_documents(app)[0])
    first = post_mock(client, csrf, "contract-key", body)
    assert first.status_code == 201, first.text
    assert first.json()["number"] == "DIADOC-0001"
    assert first.json()["status"] == "sent"
    repeated = post_mock(client, csrf, "contract-key", body)
    assert repeated.status_code == 200
    assert repeated.json()["number"] == "DIADOC-0001"
    conflict = post_mock(client, csrf, "contract-key", body | {"amount_kop": 1})
    assert conflict.status_code == 409
    assert client.get("/mock/diadoc/documents/DIADOC-9999").status_code == 404
    status = client.get("/mock/diadoc/documents/DIADOC-0001")
    assert status.status_code == 200
    assert status.json() == {"number": "DIADOC-0001", "status": "signed"}


def test_send_repeat_refresh_and_registry(tmp_path):
    app, passwords, _terminal, _csrf = setup_documents(tmp_path, key="t33-send")
    client, csrf = accountant_client(app, passwords)
    doc_key = "charge:1:act"
    assert send(client, csrf, doc_key).status_code == 303
    assert send(client, csrf, doc_key).status_code == 303
    rows = exchange_rows(app)
    assert len(rows) == 1
    assert rows[0]["external_number"] == "DIADOC-0001"
    assert rows[0]["status"] == "sent"
    assert send(client, csrf, doc_key, "refresh").status_code == 303
    assert exchange_rows(app)[0]["status"] == "signed"
    html = client.get("/documents").text
    assert "DIADOC-0001" not in html  # у акта остаётся детерминированный номер
    assert "Подписан" in html
    registry = client.get("/integrations").text
    assert "1С:Фреш" in registry and "Контур.Диадок" in registry
    assert "демо-заглушка" in registry


def test_timeout_retry_returns_one_result(tmp_path, monkeypatch):
    app, passwords, _terminal, _csrf = setup_documents(tmp_path, key="t33-timeout")
    client, csrf = accountant_client(app, passwords)
    real_post = diadoc.post_document_http

    async def flaky(*args):
        response = await real_post(*args)
        assert response.status_code == 201
        raise httpx.TimeoutException("тестовый тайм-аут")

    monkeypatch.setattr(diadoc, "post_document_http", flaky)
    assert "error=" in send(client, csrf, "charge:1:act").headers["location"]
    assert exchange_rows(app)[0]["status"] == "error"
    monkeypatch.setattr(diadoc, "post_document_http", real_post)
    assert "error=" not in send(client, csrf, "charge:1:act").headers["location"]
    rows = exchange_rows(app)
    assert len(rows) == 1 and rows[0]["external_number"] == "DIADOC-0001"
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    count = conn.execute("SELECT COUNT(*) FROM mock_diadoc_receipts").fetchone()[0]
    conn.close()
    assert count == 1


def test_roles_csrf_and_no_amount_leak(tmp_path):
    app, passwords, terminal, csrf_t = setup_documents(tmp_path, key="t33-roles")
    for role, password_key, csrf in (("terminal", "terminal", csrf_t),):
        response = terminal.get("/documents")
        assert response.status_code == 403
        assert "Доступно менеджеру и бухгалтеру" in response.text
        assert "450000" not in response.text and "4 500,00" not in response.text
        assert terminal.get("/integrations").status_code == 403
    dispatcher = TestClient(app)
    login(dispatcher, "dispatcher", passwords["dispatcher"])
    assert dispatcher.get("/documents").status_code == 403
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    denied = send(manager, csrf_m, "charge:1:act")
    assert denied.status_code == 403
    assert exchange_rows(app) == []
    accountant, _csrf = accountant_client(app, passwords)
    assert accountant.post(
        "/documents/charge:1:act/send", data={"csrf": "wrong"}
    ).status_code == 403


def test_filters_and_invoice_uses_existing_fresh_exchange(tmp_path):
    app, passwords, _terminal, _csrf = setup_documents(tmp_path, key="t33-filters")
    client, csrf = accountant_client(app, passwords)
    response = client.post(
        "/charges/1/send", data={"csrf": csrf, "return_to": "documents"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/documents?ok=")
    items = all_documents(app)
    invoice = next(item for item in items if item["kind"] == "invoice")
    assert invoice["number"] == "DEMO-0001"
    assert invoice["status"] == "sent"
    html = client.get("/documents?type=invoice").text
    assert "DEMO-0001" in html and "АКТ-А-1" not in html
    html = client.get("/documents?status=sent").text
    assert "DEMO-0001" in html and "АКТ-Р-1" not in html


def test_special_counterparty_rejected(tmp_path):
    app, passwords, terminal, csrf_t = setup_damaged(tmp_path, key="t33-rejected")
    response = post_repair(
        terminal, csrf_t, "start", "t33-rejected-start", "2026-12-05T10:20",
        contractor="Отклоняющий подрядчик",
    )
    assert response.status_code == 303
    response = post_repair(
        terminal, csrf_t, "finish", "t33-rejected-finish", "2026-12-05T11:00", cost="3200.00"
    )
    assert response.status_code == 303
    client, csrf = accountant_client(app, passwords)
    assert send(client, csrf, "repair:1:act").status_code == 303
    assert exchange_rows(app)[0]["status"] == "rejected"
    assert send(client, csrf, "repair:1:act", "refresh").status_code == 303
    assert exchange_rows(app)[0]["status"] == "rejected"


def test_restart_keeps_same_key_and_number(tmp_path):
    data_dir = tmp_path / "data"
    app, passwords, _terminal, _csrf = setup_documents(tmp_path, key="t33-restart")
    client, csrf = accountant_client(app, passwords)
    assert send(client, csrf, "charge:1:act").status_code == 303
    key = exchange_rows(app)[0]["idempotency_key"]
    restarted = create_app({"env": "test", "data_dir": data_dir})
    client2 = TestClient(restarted)
    csrf2 = login(client2, "accountant", passwords["accountant"])
    assert send(client2, csrf2, "charge:1:act").status_code == 303
    rows = exchange_rows(restarted)
    assert len(rows) == 1
    assert rows[0]["idempotency_key"] == key
    assert rows[0]["external_number"] == "DIADOC-0001"


def malformed_responses(success_status):
    json_headers = {"content-type": "application/json"}
    return [
        httpx.Response(success_status, content="{broken", headers=json_headers),
        httpx.Response(success_status, json=["not", "an", "object"]),
        httpx.Response(success_status, json={"status": "sent"}),
        httpx.Response(success_status, json={"number": "DIADOC-0001"}),
        httpx.Response(500, content="{broken", headers=json_headers),
    ]


def test_send_handles_malformed_diadoc_responses(tmp_path, monkeypatch):
    app, passwords, _terminal, _csrf = setup_documents(
        tmp_path, key="t33-malformed-send"
    )
    client, csrf = accountant_client(app, passwords)
    for response in malformed_responses(201):
        async def malformed(*args, response=response):
            return response

        monkeypatch.setattr(diadoc, "post_document_http", malformed)
        result = send(client, csrf, "charge:1:act")
        assert result.status_code == 303
        assert "error=" in result.headers["location"]
        exchange = exchange_rows(app)[0]
        assert exchange["status"] == "error"
        expected = "HTTP 500" if response.status_code == 500 else diadoc.INVALID_RESPONSE_MESSAGE
        assert exchange["last_error"] == expected


def test_refresh_handles_malformed_diadoc_responses(tmp_path, monkeypatch):
    app, passwords, _terminal, _csrf = setup_documents(
        tmp_path, key="t33-malformed-refresh"
    )
    client, csrf = accountant_client(app, passwords)
    assert send(client, csrf, "charge:1:act").status_code == 303
    for response in malformed_responses(200):
        if response.status_code == 200 and response.content == b'{"status":"sent"}':
            continue
        async def malformed(*args, response=response):
            return response

        monkeypatch.setattr(diadoc, "get_document_http", malformed)
        result = send(client, csrf, "charge:1:act", action="refresh")
        assert result.status_code == 303
        assert "error=" in result.headers["location"]
        exchange = exchange_rows(app)[0]
        assert exchange["status"] == "error"
        expected = "HTTP 500" if response.status_code == 500 else diadoc.INVALID_RESPONSE_MESSAGE
        assert exchange["last_error"] == expected
