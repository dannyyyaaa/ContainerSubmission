"""Пункт 8: таймлайн перемещений в карточке контейнера."""
import sqlite3

from fastapi.testclient import TestClient

from app import db, events, iso
from app.main import create_app
from tools.accounts import create_accounts


def make_number(prefix10):
    return prefix10 + str(iso.expected_check_digit(prefix10))


NUMBER = make_number("CSQU305438")
EMPTY = make_number("MSCU123456")


def make_client(tmp_path, role="dispatcher"):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": role, "password": passwords[role]},
        follow_redirects=False,
    )
    return app, client, passwords


def add_container(app, number):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.execute(
        "INSERT INTO containers (number, type, created_at) VALUES (?, ?, ?)",
        (number, "40HC", "2026-12-01T00:00:00Z"),
    )
    conn.commit()
    conn.close()


def add_event(app, number, kind, occurred_at, payload):
    conn = db.connect(app.state.config["db_path"])
    try:
        with db.operation(conn):
            cid = conn.execute(
                "SELECT id FROM containers WHERE number = ?", (number,)
            ).fetchone()["id"]
            actor = conn.execute(
                "SELECT id FROM users WHERE login = 'dispatcher'"
            ).fetchone()["id"]
            events.append(conn, cid, kind, occurred_at, actor, payload)
    finally:
        conn.close()


def test_moves_timeline_shows_terminal_chain(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_container(app, NUMBER)
    add_event(
        app, NUMBER, "ARRIVED", "2026-12-01T05:00:00Z",
        {"location": "Терминал Север", "load": "empty", "condition": "ok"},
    )
    add_event(
        app, NUMBER, "ARRIVED", "2026-12-03T06:00:00Z",
        {"location": "Терминал Юг", "load": "laden", "condition": "ok"},
    )
    add_event(
        app, NUMBER, "ISSUED", "2026-12-04T06:00:00Z",
        {"tenant": "ООО Демо", "rate_kop": 150000, "free_days": 0},
    )
    add_event(
        app, NUMBER, "RETURNED", "2026-12-05T07:00:00Z",
        {"location": "Терминал Север", "load": "empty"},
    )
    html = client.get(f"/containers/{NUMBER}").text
    assert "moves-panel" in html
    assert "Перемещения" in html

    first = html.index("Терминал Север")
    second = html.index("Терминал Юг")
    third = html.index("Терминал Север", second)
    assert first < second < third
    assert "01.12.2026 08:00" in html
    assert "03.12.2026 09:00" in html
    assert "05.12.2026 10:00" in html
    assert "прибытие" in html
    assert "возврат" in html


def test_moves_timeline_empty_state(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_container(app, EMPTY)
    html = client.get(f"/containers/{EMPTY}").text
    assert "moves-panel" in html
    assert "Перемещений пока нет." in html


def test_moves_timeline_visible_to_all_roles(tmp_path):
    app, client, passwords = make_client(tmp_path)
    add_container(app, NUMBER)
    add_event(
        app, NUMBER, "ARRIVED", "2026-12-01T05:00:00Z",
        {"location": "Терминал Север", "load": "empty", "condition": "ok"},
    )
    for role in ("manager", "accountant", "terminal"):
        other = TestClient(app)
        other.post(
            "/login",
            data={"login": role, "password": passwords[role]},
            follow_redirects=False,
        )
        html = other.get(f"/containers/{NUMBER}").text
        assert "moves-timeline" in html
        assert "Терминал Север" in html
