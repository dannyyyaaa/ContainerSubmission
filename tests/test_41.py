"""Пункт 6: счётчик «начисления без счёта» в шапке для бухгалтера."""
import sqlite3

from fastapi.testclient import TestClient

from app import billing, db, events, iso
from app.main import create_app
from tools.accounts import create_accounts


def make_number(prefix10):
    return prefix10 + str(iso.expected_check_digit(prefix10))


NUMBER = make_number("CSQU305438")


def make_client(tmp_path, role="accountant"):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": role, "password": passwords[role]},
        follow_redirects=False,
    )
    return app, client, passwords


def add_charge(app):
    conn_raw = sqlite3.connect(str(app.state.config["db_path"]))
    conn_raw.execute(
        "INSERT INTO containers (number, type, created_at) VALUES (?, ?, ?)",
        (NUMBER, "40HC", "2026-12-01T00:00:00Z"),
    )
    conn_raw.commit()
    conn_raw.close()
    conn = db.connect(app.state.config["db_path"])
    try:
        with db.operation(conn):
            cid = conn.execute(
                "SELECT id FROM containers WHERE number = ?", (NUMBER,)
            ).fetchone()["id"]
            actor = conn.execute(
                "SELECT id FROM users WHERE login = 'manager'"
            ).fetchone()["id"]
            issue = events.append(
                conn, cid, "ISSUED", "2026-12-01T06:00:00Z", actor,
                {"tenant": "ООО Демо", "rate_kop": 150000, "free_days": 2},
            )
            returned = events.append(
                conn, cid, "RETURNED", "2026-12-05T07:00:00Z", actor,
                {"location": "Терминал Север", "load": "empty"},
            )
            billing.record_charge(conn, issue, returned)
    finally:
        conn.close()


def test_accountant_sees_unbilled_counter(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_charge(app)
    html = client.get("/").text
    assert "unbilled-link" in html
    assert "Начисления без счёта: 1" in html

    summary = client.get("/summary").text
    assert "Начисления без счёта: 1" in summary


def test_counter_drops_after_invoice_created(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_charge(app)
    assert "Начисления без счёта: 1" in client.get("/").text

    conn = sqlite3.connect(str(app.state.config["db_path"]))
    charge_id = conn.execute("SELECT id FROM charges").fetchone()[0]
    conn.close()
    csrf = client.get("/").text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    response = client.post(
        f"/charges/{charge_id}/send",
        data={"csrf": csrf},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "Начисления без счёта: 0" in client.get("/").text


def test_other_roles_have_no_unbilled_counter(tmp_path):
    app, client, passwords = make_client(tmp_path)
    add_charge(app)
    for role in ("manager", "dispatcher", "terminal"):
        other = TestClient(app)
        other.post(
            "/login",
            data={"login": role, "password": passwords[role]},
            follow_redirects=False,
        )
        assert "unbilled-link" not in other.get("/").text
