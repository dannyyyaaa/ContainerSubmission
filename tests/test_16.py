"""Задача 16: кнопки «Отправить»/«Обновить статус» — HTTP-обмен с mock «1С:Фреш»."""
import sqlite3

import httpx
import pytest
from fastapi.testclient import TestClient

from app import exchange
from app.main import create_app
from test_15 import accountant_client, charge_id, login, setup_charge

NUMBER = "CSQU3054383"


def invoice_row(app):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM invoices").fetchone()
    conn.close()
    return row


def receipts_count(app):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    count = conn.execute("SELECT COUNT(*) FROM mock_receipts").fetchone()[0]
    conn.close()
    return count


def send(client, csrf, cid, action="send"):
    return client.post(
        f"/charges/{cid}/{action}",
        data={"csrf": csrf},
        follow_redirects=False,
    )


def test_send_and_refresh_via_card(tmp_path):
    """Обе кнопки вызывают HTTP mock и обновляют сохранённый статус."""
    app, passwords = setup_charge(tmp_path, key="t16-a")
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    html = client.get(f"/containers/{NUMBER}").text
    assert "Заглушка 1С:Фреш" in html
    assert f'/charges/{cid}/send' in html
    assert f'/charges/{cid}/refresh' in html
    assert "Отправить" in html and "Обновить статус" in html

    sent = send(client, csrf, cid)
    assert sent.status_code == 303, sent.text
    inv = invoice_row(app)
    assert inv["number"] == "DEMO-0001"
    assert inv["status"] == "issued"
    assert inv["last_error"] is None
    assert receipts_count(app) == 1

    refreshed = send(client, csrf, cid, action="refresh")
    assert refreshed.status_code == 303, refreshed.text
    inv = invoice_row(app)
    assert inv["status"] == "issued"
    html = client.get(f"/containers/{NUMBER}").text
    assert "DEMO-0001" in html


def test_timeout_after_create_retry_same_key(tmp_path, monkeypatch):
    """Тайм-аут после создания: ошибка сохранена, повтор без второго счёта."""
    app, passwords = setup_charge(tmp_path, key="t16-b")
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)

    real_post = exchange.post_invoice_http

    async def flaky(app_, cookie, csrf_, key, body):
        response = await real_post(app_, cookie, csrf_, key, body)
        assert response.status_code == 201
        raise httpx.TimeoutException("сеть не ответила")

    monkeypatch.setattr(exchange, "post_invoice_http", flaky)
    sent = send(client, csrf, cid)
    assert sent.status_code == 303
    assert "error=" in sent.headers["location"]
    inv = invoice_row(app)
    assert inv["status"] == "error"
    assert inv["last_error"] == exchange.TIMEOUT_MESSAGE
    assert receipts_count(app) == 1

    monkeypatch.setattr(exchange, "post_invoice_http", real_post)
    retried = send(client, csrf, cid)
    assert retried.status_code == 303
    assert "error=" not in retried.headers["location"]
    inv = invoice_row(app)
    assert inv["number"] == "DEMO-0001"
    assert inv["status"] == "issued"
    assert inv["last_error"] is None
    assert receipts_count(app) == 1


def test_restart_reuses_key_no_second_invoice(tmp_path):
    """После перезапуска приложения повтор использует прежний ключ, счёт один."""
    data_dir = tmp_path / "data"
    app, passwords = setup_charge(tmp_path, key="t16-c")
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    assert send(client, csrf, cid).status_code == 303
    first = invoice_row(app)
    assert first["number"] == "DEMO-0001"

    restarted = create_app({"env": "test", "data_dir": data_dir})
    client2 = TestClient(restarted)
    csrf2 = login(client2, "accountant", passwords["accountant"])
    assert send(client2, csrf2, cid).status_code == 303
    inv = invoice_row(restarted)
    assert inv["number"] == "DEMO-0001"
    assert inv["key"] == first["key"]
    assert receipts_count(restarted) == 1


def test_terminal_forbidden(tmp_path):
    """Терминал не может отправлять счёт и обновлять статус."""
    app, passwords = setup_charge(tmp_path, key="t16-d")
    cid = charge_id(app)
    terminal = TestClient(app)
    csrf_t = login(terminal, "terminal", passwords["terminal"])
    assert send(terminal, csrf_t, cid).status_code == 403
    assert send(terminal, csrf_t, cid, action="refresh").status_code == 403
    assert invoice_row(app) is None


def test_accountant_bad_csrf_rejected(tmp_path):
    """Неверный CSRF на кнопках бухгалтера отклоняется."""
    app, passwords = setup_charge(tmp_path, key="t16-e")
    client, _csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    response = client.post(f"/charges/{cid}/send", data={"csrf": "wrong"})
    assert response.status_code == 403
    assert invoice_row(app) is None


def test_refresh_before_send_shows_error(tmp_path):
    """Обновление статуса до отправки — понятная ошибка, счёт не создаётся."""
    app, passwords = setup_charge(tmp_path, key="t16-f")
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    response = send(client, csrf, cid, action="refresh")
    assert response.status_code == 303
    assert "error=" in response.headers["location"]
    assert receipts_count(app) == 0


def malformed_responses(success_status):
    json_headers = {"content-type": "application/json"}
    return [
        httpx.Response(success_status, content="{broken", headers=json_headers),
        httpx.Response(success_status, json=["not", "an", "object"]),
        httpx.Response(success_status, json={"status": "issued"}),
        httpx.Response(success_status, json={"number": "DEMO-0001"}),
        httpx.Response(500, content="{broken", headers=json_headers),
    ]


def test_send_handles_malformed_mock_responses(tmp_path, monkeypatch):
    app, passwords = setup_charge(tmp_path, key="t16-malformed-send")
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    for response in malformed_responses(201):
        async def malformed(*args, response=response):
            return response

        monkeypatch.setattr(exchange, "post_invoice_http", malformed)
        result = send(client, csrf, cid)
        assert result.status_code == 303
        assert "error=" in result.headers["location"]
        invoice = invoice_row(app)
        assert invoice["status"] == "error"
        expected = "HTTP 500" if response.status_code == 500 else exchange.INVALID_RESPONSE_MESSAGE
        assert invoice["last_error"] == expected


def test_refresh_handles_malformed_mock_responses(tmp_path, monkeypatch):
    app, passwords = setup_charge(tmp_path, key="t16-malformed-refresh")
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    assert send(client, csrf, cid).status_code == 303
    for response in malformed_responses(200):
        if response.status_code == 200 and response.content == b'{"status":"issued"}':
            continue
        async def malformed(*args, response=response):
            return response

        monkeypatch.setattr(exchange, "get_invoice_http", malformed)
        result = send(client, csrf, cid, action="refresh")
        assert result.status_code == 303
        assert "error=" in result.headers["location"]
        invoice = invoice_row(app)
        assert invoice["status"] == "error"
        expected = "HTTP 500" if response.status_code == 500 else exchange.INVALID_RESPONSE_MESSAGE
        assert invoice["last_error"] == expected
