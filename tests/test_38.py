"""Прогноз открытой аренды и ожидаемая дата возврата."""
import sqlite3

from app import billing, db, events, summary
from test_11 import issue, setup_assigned
from test_24 import NUMBER


def _synthetic_db(tmp_path):
    path = tmp_path / "forecast.db"
    db.init_db(path)
    conn = db.connect(path)
    with db.operation(conn):
        actor = conn.execute(
            "INSERT INTO users (login, password_hash, role)"
            " VALUES ('synthetic', 'x', 'dispatcher')"
        ).lastrowid
        for cid, number in ((1, "TEST000001"), (2, "TEST000002")):
            conn.execute(
                "INSERT INTO containers (id, number, type, created_at)"
                " VALUES (?, ?, '40HC', '2026-12-01T00:00:00Z')",
                (cid, number),
            )
    return conn, actor


def test_open_rent_forecast_days_amount_and_overdue(tmp_path):
    conn, actor = _synthetic_db(tmp_path)
    try:
        with db.operation(conn):
            issued = events.append(conn, 1, "ISSUED", "2026-12-01T06:00:00Z", actor, {
                "tenant": "Синтетический клиент", "rate_kop": 150000,
                "free_days": 2,
            })
            billing.save_expectation(conn, issued.id, "2026-12-05")
        forecast = billing.open_rent_forecast(conn, 1, "2026-12-10T12:00:00Z")
        early = billing.open_rent_forecast(conn, 1, "2026-12-03T12:00:00Z")
    finally:
        conn.close()
    assert forecast["total_days"] == 10
    assert forecast["amount_kop"] == 1200000
    assert forecast["amount_rub"] == "12 000,00"
    assert forecast["expected_date"] == "05.12.2026"
    assert forecast["overdue_days"] == 5
    assert early["total_days"] == 3
    assert early["overdue_days"] == 0
    assert early["expected_date"] == "05.12.2026"


def test_expectation_repeat_ignored_and_forecast_closes_on_return(tmp_path):
    conn, actor = _synthetic_db(tmp_path)
    try:
        with db.operation(conn):
            first = events.append(conn, 1, "ISSUED", "2026-12-01T06:00:00Z", actor, {
                "tenant": "Синтетический клиент", "rate_kop": 100,
                "free_days": 0,
            })
            billing.save_expectation(conn, first.id, "2026-12-05")
            billing.save_expectation(conn, first.id, "2026-12-06")
            events.append(conn, 2, "ISSUED", "2026-12-01T06:00:00Z", actor, {
                "tenant": "Синтетический клиент", "rate_kop": 100,
                "free_days": 0,
            })
        saved = conn.execute(
            "SELECT expected_date FROM rent_expectations WHERE issue_event_id = ?",
            (first.id,),
        ).fetchone()
        without = billing.open_rent_forecast(conn, 2, "2026-12-10T12:00:00Z")
        with db.operation(conn):
            events.append(conn, 1, "RETURNED", "2026-12-05T10:00:00Z", actor, {
                "location": "Терминал Север", "load": "empty",
            })
        closed = billing.open_rent_forecast(conn, 1, "2026-12-10T12:00:00Z")
    finally:
        conn.close()
    assert saved["expected_date"] == "2026-12-05"
    assert without is not None
    assert without["expected_date"] is None
    assert without["overdue_days"] == 0
    assert closed is None


def test_issue_form_saves_expected_date_card_and_attention(tmp_path):
    app, _passwords, client, csrf = setup_assigned(tmp_path)
    form = client.get(f"/containers/{NUMBER}").text
    assert 'type="date" name="expected_date"' in form
    bad = issue(client, csrf, key="t38-bad", expected_date="05.12.2026")
    assert bad.status_code == 200
    assert "ГГГГ-ММ-ДД" in bad.text
    assert sqlite3.connect(str(app.state.config["db_path"])).execute(
        "SELECT COUNT(*) FROM events WHERE kind = 'ISSUED'"
    ).fetchone()[0] == 0
    response = issue(client, csrf, key="t38-issue", expected_date="2026-12-05")
    assert response.status_code == 303, response.text
    conn = db.connect(app.state.config["db_path"])
    try:
        stored = conn.execute(
            "SELECT re.expected_date FROM rent_expectations re"
            " JOIN events e ON e.id = re.issue_event_id"
            " WHERE e.kind = 'ISSUED'"
        ).fetchone()
        rows = [{"id": r["id"], "number": r["number"]} for r in conn.execute(
            "SELECT id, number FROM containers WHERE number = ?", (NUMBER,)
        )]
        states = {
            row["id"]: events.reduce([
                events.Event.from_row(event) for event in conn.execute(
                    "SELECT * FROM events WHERE container_id = ?", (row["id"],)
                ).fetchall()
            ]) for row in rows
        }
        items = summary.attention_items(
            conn, rows, states, "2026-12-10T12:00:00Z"
        )
        future = summary.attention_items(
            conn, rows, states, "2026-12-03T12:00:00Z"
        )
    finally:
        conn.close()
    assert stored["expected_date"] == "2026-12-05"
    assert {
        "number": NUMBER, "kind": "rent_overdue",
        "label": "Возврат просрочен 5 дн.",
    } in items
    assert not [item for item in future if item["kind"] == "rent_overdue"]
    card = client.get(
        f"/containers/{NUMBER}", params={"as_of": "2026-12-10T12:00"}
    ).text
    assert "Аренда открыта 10 дн." in card
    assert "оценка 12 000,00 руб." in card
    assert "возврат ожидался 05.12.2026" in card
    assert "просрочен 5 дн." in card
    early_card = client.get(
        f"/containers/{NUMBER}", params={"as_of": "2026-12-03T12:00"}
    ).text
    assert "возврат ожидается 05.12.2026" in early_card
    assert "просрочен" not in early_card
