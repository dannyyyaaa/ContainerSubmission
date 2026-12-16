"""Пункт 9: акт сверки по арендатору с экспортом CSV/XLSX."""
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


def add_charge(app, tenant="ООО Демо", returned_at="2026-12-05T07:00:00Z"):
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
                {"tenant": tenant, "rate_kop": 150000, "free_days": 2},
            )
            returned = events.append(
                conn, cid, "RETURNED", returned_at, actor,
                {"location": "Терминал Север", "load": "empty"},
            )
            charge = billing.record_charge(conn, issue, returned)
    finally:
        conn.close()
    return charge


def test_statement_shows_charges_and_total(tmp_path):
    app, client, _ = make_client(tmp_path)
    charge = add_charge(app)
    html = client.get(
        "/documents/statement",
        params={
            "tenant": "ООО Демо",
            "period_from": "2026-12-01",
            "period_to": "2026-12-31",
        },
    ).text
    assert "Акт сверки" in html
    assert "ООО Демо" in html
    assert NUMBER in html
    assert "Итого" in html
    assert billing.format_rub(charge["amount_kop"]) in html


def test_statement_period_filters_out_other_returns(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_charge(app, returned_at="2026-12-05T07:00:00Z")
    html = client.get(
        "/documents/statement",
        params={
            "tenant": "ООО Демо",
            "period_from": "2026-11-01",
            "period_to": "2026-11-30",
        },
    ).text
    assert "начислений нет" in html
    assert NUMBER not in html


def test_statement_link_from_documents_page(tmp_path):
    app, client, _ = make_client(tmp_path)
    html = client.get("/documents").text
    assert 'href="/documents/statement"' in html


def test_statement_csv_and_xlsx_export(tmp_path):
    app, client, _ = make_client(tmp_path)
    charge = add_charge(app)
    params = {
        "tenant": "ООО Демо",
        "period_from": "2026-12-01",
        "period_to": "2026-12-31",
    }
    csv_resp = client.get(
        "/documents/statement", params={**params, "format": "csv"}
    )
    assert csv_resp.status_code == 200
    assert csv_resp.headers["content-type"].startswith("text/csv")
    body = csv_resp.content.decode("utf-8-sig")
    assert NUMBER in body
    assert "Итого" in body
    assert billing.format_rub(charge["amount_kop"]) in body

    xlsx_resp = client.get(
        "/documents/statement", params={**params, "format": "xlsx"}
    )
    assert xlsx_resp.status_code == 200
    assert "spreadsheetml" in xlsx_resp.headers["content-type"]
    assert xlsx_resp.content[:2] == b"PK"


def test_statement_forbidden_for_dispatcher_and_terminal(tmp_path):
    app, client, passwords = make_client(tmp_path)
    assert client.get("/documents/statement").status_code == 200
    for role in ("dispatcher", "terminal"):
        other = TestClient(app)
        other.post(
            "/login",
            data={"login": role, "password": passwords[role]},
            follow_redirects=False,
        )
        assert other.get("/documents/statement").status_code == 403


def test_statement_requires_login(tmp_path):
    app, _, _ = make_client(tmp_path)
    anon = TestClient(app)
    resp = anon.get("/documents/statement", follow_redirects=False)
    assert resp.status_code == 303
    assert resp.headers["location"] == "/login"
