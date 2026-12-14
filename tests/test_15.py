"""Задача 15: локальный mock «1С:Фреш» — POST/GET счетов с идемпотентностью."""
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def login(client, role, password):
    client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )
    html = client.get("/").text
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def setup_charge(tmp_path, key="t15"):
    """Парк и начисление: прибытие, выдача, возврат. Возвращает (app, passwords)."""
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    dispatcher = TestClient(app)
    csrf_d = login(dispatcher, "dispatcher", passwords["dispatcher"])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    html = dispatcher.post(
        "/imports/preview",
        data={"csrf": csrf_d},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))
    dispatcher.post(f"/imports/{import_id}/confirm", data={"csrf": csrf_d})
    dispatcher.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED",
            "occurred_at": "2026-12-01T08:00",
            "csrf": csrf_d,
            "request_key": f"{key}-arrived",
            "location": "Терминал Север",
            "load": "empty",
            "condition": "ok",
        },
    )
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    for action, at, extra in (
        ("issue", "2026-12-01T09:00",
         {"tenant": "ООО «Демо»", "rate": "1500.00", "free_days": "2"}),
        ("return", "2026-12-05T10:00",
         {"location": "Терминал Север", "load": "empty"}),
    ):
        payload = {
            "action": action,
            "occurred_at": at,
            "csrf": csrf_m,
            "request_key": f"{key}-{action}",
        }
        payload.update(extra)
        response = manager.post(
            f"/containers/{NUMBER}/rent", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    return app, passwords


def accountant_client(app, passwords):
    client = TestClient(app)
    csrf = login(client, "accountant", passwords["accountant"])
    return client, csrf


def charge_id(app):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    row = conn.execute("SELECT id FROM charges").fetchone()
    conn.close()
    assert row is not None
    return row[0]


def payload(charge_id, amount=450000, container=NUMBER):
    return {
        "charge_id": charge_id,
        "container": container,
        "amount_kop": amount,
        "currency": "RUB",
    }


def post_invoice(client, csrf, key, body):
    return client.post(
        "/mock/fresh/invoices",
        json=body,
        headers={"Idempotency-Key": key, "X-CSRF-Token": csrf},
    )


def test_create_201_demo_number(tmp_path):
    """Создание на чистой базе: 201, DEMO-0001, status issued, запись в mock_receipts."""
    app, passwords = setup_charge(tmp_path)
    client, csrf = accountant_client(app, passwords)
    response = post_invoice(client, csrf, "key-1", payload(charge_id(app)))
    assert response.status_code == 201, response.text
    data = response.json()
    assert data["number"] == "DEMO-0001"
    assert data["status"] == "issued"
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    rows = conn.execute("SELECT key, number, status FROM mock_receipts").fetchall()
    conn.close()
    assert rows == [("key-1", "DEMO-0001", "issued")]


def test_idempotent_repeat_200(tmp_path):
    """Повтор с тем же ключом и телом: 200, тот же номер, без второго счёта."""
    app, passwords = setup_charge(tmp_path)
    client, csrf = accountant_client(app, passwords)
    body = payload(charge_id(app))
    first = post_invoice(client, csrf, "key-1", body)
    assert first.status_code == 201
    again = post_invoice(client, csrf, "key-1", body)
    assert again.status_code == 200
    assert again.json()["number"] == first.json()["number"]
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    count = conn.execute("SELECT COUNT(*) FROM mock_receipts").fetchone()[0]
    conn.close()
    assert count == 1


def test_same_key_other_payload_409(tmp_path):
    """Тот же ключ с другим телом даёт 409."""
    app, passwords = setup_charge(tmp_path)
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    assert post_invoice(client, csrf, "key-1", payload(cid)).status_code == 201
    conflict = post_invoice(client, csrf, "key-1", payload(cid, amount=1))
    assert conflict.status_code == 409


def test_unknown_invoice_404(tmp_path):
    """Запрос неизвестного номера счёта даёт 404."""
    app, passwords = setup_charge(tmp_path)
    client, csrf = accountant_client(app, passwords)
    assert client.get("/mock/fresh/invoices/DEMO-9999").status_code == 404


def test_get_invoice_status(tmp_path):
    """После создания GET возвращает номер и статус issued."""
    app, passwords = setup_charge(tmp_path)
    client, csrf = accountant_client(app, passwords)
    created = post_invoice(client, csrf, "key-1", payload(charge_id(app)))
    number = created.json()["number"]
    got = client.get(f"/mock/fresh/invoices/{number}")
    assert got.status_code == 200
    assert got.json() == {"number": number, "status": "issued"}


def test_mismatch_and_foreign_role_rejected(tmp_path):
    """Неверная сумма/контейнер отклонены; другая роль и неверный CSRF — 403."""
    app, passwords = setup_charge(tmp_path)
    client, csrf = accountant_client(app, passwords)
    cid = charge_id(app)
    assert post_invoice(client, csrf, "k-a", payload(cid, amount=1)).status_code == 400
    assert post_invoice(
        client, csrf, "k-b", payload(cid, container="MSCU1234567")
    ).status_code == 400
    assert post_invoice(
        client, csrf, "k-c", payload(cid, container=NUMBER) | {"currency": "USD"}
    ).status_code == 400
    assert post_invoice(
        client, csrf, "k-d", payload(999999)
    ).status_code == 404
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    denied = post_invoice(manager, csrf_m, "k-e", payload(cid))
    assert denied.status_code == 403
    assert manager.get("/mock/fresh/invoices/DEMO-0001").status_code == 403
    bad_csrf = post_invoice(client, "wrong", "k-f", payload(cid))
    assert bad_csrf.status_code == 403
    no_key = client.post(
        "/mock/fresh/invoices",
        json=payload(cid),
        headers={"X-CSRF-Token": csrf},
    )
    assert no_key.status_code == 400
