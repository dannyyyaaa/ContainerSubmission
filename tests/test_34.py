"""Регрессии итогового аудита: replay, срезы, деньги, права и внимание."""
import sqlite3

import pytest

from app import db, events, messages, repairs, summary
from app.main import parse_rate_kop
from test_11 import issue, setup_assigned
from test_24 import NUMBER, make_clients, run_chronology


def scalar(app, sql, params=()):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    try:
        return conn.execute(sql, params).fetchone()[0]
    finally:
        conn.close()


def test_old_return_replay_after_next_issue_keeps_previous_result(tmp_path):
    app, clients, csrf = make_clients(tmp_path, "t34-return")
    run_chronology(clients, csrf, "t34-return")
    assert issue(
        clients["manager"], csrf["manager"], key="t34-next-issue",
        at="2026-12-06T09:00",
    ).status_code == 303
    response = clients["manager"].post(
        f"/containers/{NUMBER}/rent",
        data={
            "action": "return", "occurred_at": "2026-12-05T10:00",
            "csrf": csrf["manager"], "request_key": "t34-return-return",
            "location": "Терминал Север", "load": "empty",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert scalar(app, "SELECT COUNT(*) FROM charges") == 1
    assert scalar(
        app, "SELECT COUNT(*) FROM events WHERE request_key = ?",
        ("t34-return-return",),
    ) == 1


def test_old_repair_start_replay_after_finish_keeps_previous_result(tmp_path):
    app, clients, csrf = make_clients(tmp_path, "t34-start")
    run_chronology(clients, csrf, "t34-start")
    response = clients["terminal"].post(
        f"/containers/{NUMBER}/repair",
        data={
            "action": "start", "occurred_at": "2026-12-05T10:20",
            "csrf": csrf["terminal"], "request_key": "t34-start-start",
            "contractor": "ДемоСервис",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert scalar(app, "SELECT COUNT(*) FROM repairs") == 1
    assert scalar(app, "SELECT COUNT(*) FROM events WHERE kind = 'REPAIR_STARTED'") == 1


def test_inspection_replay_does_not_require_or_store_second_photo(tmp_path):
    app, clients, csrf = make_clients(tmp_path, "t34-inspection")
    run_chronology(clients, csrf, "t34-inspection")
    response = clients["terminal"].post(
        f"/containers/{NUMBER}/inspection",
        data={
            "occurred_at": "2026-12-05T10:10", "csrf": csrf["terminal"],
            "request_key": "t34-inspection-insp", "description": "вмятина двери",
            "damaged": "on",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    assert scalar(app, "SELECT COUNT(*) FROM inspections") == 1
    assert len(list(app.state.config["photos_dir"].glob("*.jpg"))) == 1


def test_historical_card_hides_future_charges_repairs_and_documents(tmp_path):
    _app, clients, csrf = make_clients(tmp_path, "t34-slice")
    run_chronology(clients, csrf, "t34-slice")
    card = clients["manager"].get(
        f"/containers/{NUMBER}", params={"as_of": "2026-12-02T00:00"}
    ).text
    assert "Состояние на 02.12.2026 00:00" in card
    for future in ("4 500,00", "3 200,00", "АКТ-А", "АКТ-Р"):
        assert future not in card
    assert "<h2>Документы</h2>" not in card
    during_repair = clients["manager"].get(
        f"/containers/{NUMBER}", params={"as_of": "2026-12-05T10:30"}
    ).text
    assert "ремонт открыт" in during_repair
    assert "3 200,00" not in during_repair
    assert "АКТ-Р" not in during_repair


def test_damaged_arrival_has_inspection_path_only_for_allowed_roles(tmp_path):
    _app, clients, csrf = make_clients(tmp_path, "t34-damaged")
    response = clients["dispatcher"].post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED", "occurred_at": "2026-12-01T08:00",
            "csrf": csrf["dispatcher"], "request_key": "t34-damaged-arrival",
            "location": "Терминал Север", "load": "empty", "condition": "damaged",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    terminal_card = clients["terminal"].get(f"/containers/{NUMBER}").text
    assert f'href="/containers/{NUMBER}/inspection"' in terminal_card
    assert "Проведите осмотр повреждения" in terminal_card
    for role in ("manager", "accountant"):
        card = clients[role].get(f"/containers/{NUMBER}").text
        assert f'href="/containers/{NUMBER}/inspection"' not in card
        assert clients[role].get(f"/containers/{NUMBER}/inspection").status_code == 403


def test_money_parsers_accept_comma_and_enforce_limits():
    assert parse_rate_kop("1500,25") == 150025
    assert repairs.parse_cost_kop("3200,05") == 320005
    for parser in (parse_rate_kop, repairs.parse_cost_kop):
        with pytest.raises(events.EventError, match="максимум"):
            parser("10000000000000000000")
    with pytest.raises(events.EventError, match="3650"):
        events.build_payload("ISSUED", {
            "tenant": "Синтетический клиент", "rate_kop": 100, "free_days": 3651,
        })
    with pytest.raises(events.EventError, match="1000000000000"):
        events.build_payload("REPAIR_FINISHED", {"cost_kop": events.MAX_MONEY_KOP + 1})


def test_forms_reject_overflow_and_store_comma_rate_as_integer(tmp_path):
    app, _passwords, client, csrf = setup_assigned(tmp_path)
    response = issue(client, csrf, rate="10000000000000000000")
    assert response.status_code == 200 and "максимум" in response.text
    assert scalar(app, "SELECT COUNT(*) FROM events WHERE kind = 'ISSUED'") == 0
    response = issue(client, csrf, free_days="3651")
    assert response.status_code == 200 and "3650" in response.text
    response = issue(client, csrf, rate="1500,25")
    assert response.status_code == 303, response.text
    conn = db.connect(app.state.config["db_path"])
    try:
        row = conn.execute("SELECT * FROM events WHERE kind = 'ISSUED'").fetchone()
        saved = events.Event.from_row(row)
    finally:
        conn.close()
    assert saved.payload["rate_kop"] == 150025
    assert isinstance(saved.payload["rate_kop"], int)


def test_late_event_error_uses_moscow_time_not_utc_iso():
    refusal = messages.refusal_from_error(
        "время 2026-11-30T07:00:00Z раньше последнего события "
        "2026-12-01T06:00:00Z: поздний ввод"
    )
    assert "30.11.2026 10:00 (Москва)" in refusal.reason
    assert "01.12.2026 09:00 (Москва)" in refusal.reason
    assert "2026-11-30T07:00:00Z" not in refusal.reason


def test_attention_rent_and_repair_thresholds(tmp_path):
    path = tmp_path / "attention.db"
    db.init_db(path)
    conn = db.connect(path)
    rows = [{"id": 1, "number": "TEST000001"}, {"id": 2, "number": "TEST000002"}]
    try:
        with db.operation(conn):
            actor = conn.execute(
                "INSERT INTO users (login, password_hash, role) VALUES ('synthetic', 'x', 'dispatcher')"
            ).lastrowid
            for row in rows:
                conn.execute(
                    "INSERT INTO containers (id, number, type, created_at) VALUES (?, ?, '40HC', ?)",
                    (row["id"], row["number"], "2026-12-01T00:00:00Z"),
                )
            events.append(conn, 1, "ISSUED", "2026-12-01T06:00:00Z", actor, {
                "tenant": "Синтетический клиент", "rate_kop": 100, "free_days": 0,
            })
            events.append(conn, 2, "ARRIVED", "2026-12-01T06:00:00Z", actor, {
                "location": "Тест", "load": "empty", "condition": "damaged",
            })
            events.append(conn, 2, "REPAIR_STARTED", "2026-12-01T06:00:00Z", actor, {
                "contractor": "Синтетический сервис",
            })
        states = {
            row["id"]: events.reduce([
                events.Event.from_row(event) for event in conn.execute(
                    "SELECT * FROM events WHERE container_id = ?", (row["id"],)
                ).fetchall()
            ]) for row in rows
        }
        early = summary.attention_items(conn, rows, states, "2026-12-02T05:59:00Z")
        on_threshold = summary.attention_items(conn, rows, states, "2026-12-04T06:00:00Z")
    finally:
        conn.close()
    assert early == []
    assert {item["kind"] for item in on_threshold} == {"rent", "repair"}
    assert all("порог" in item["label"] for item in on_threshold)
