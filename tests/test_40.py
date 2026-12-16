"""Пункт 5: групповые операции на доске (только диспетчер)."""
import sqlite3

from fastapi.testclient import TestClient

from app import iso
from app.main import create_app
from tools.accounts import create_accounts


def make_number(prefix10):
    return prefix10 + str(iso.expected_check_digit(prefix10))


N1 = make_number("CSQU305438")
N2 = make_number("MSCU123456")
N3 = make_number("TCLU765432")


def make_client(tmp_path, role="dispatcher"):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": role, "password": passwords[role]},
        follow_redirects=False,
    )
    return app, client


def add_container(app, number):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.execute(
        "INSERT INTO containers (number, type, created_at) VALUES (?, ?, ?)",
        (number, "40HC", "2026-12-01T00:00:00Z"),
    )
    conn.commit()
    conn.close()


def board_form(client):
    html = client.get("/").text
    csrf = html.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    token = html.split('name="bulk_token" value="', 1)[1].split('"', 1)[0]
    return csrf, token, html


def event_count(app, kind=None):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    if kind:
        count = conn.execute(
            "SELECT COUNT(*) FROM events WHERE kind = ?", (kind,)
        ).fetchone()[0]
    else:
        count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    conn.close()
    return count


def test_bulk_assign_two_containers_and_report(tmp_path):
    app, client = make_client(tmp_path)
    add_container(app, N1)
    add_container(app, N2)
    csrf, token, html = board_form(client)
    assert "/containers/bulk" in html
    assert f'value="{N1}"' in html

    response = client.post(
        "/containers/bulk",
        data={
            "csrf": csrf,
            "bulk_token": token,
            "action": "assign",
            "number": [N1, N2],
            "occurred_at": "2026-12-10T10:00",
            "trip": "TR-204",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert "bulk_saved=2" in response.headers["location"]
    assert "bulk_failed=0" in response.headers["location"]

    report = client.get(response.headers["location"]).text
    assert "записано 2, отклонено 0" in report
    assert event_count(app, "ASSIGNED") == 2

    conn = sqlite3.connect(str(app.state.config["db_path"]))
    keys = [
        row[0]
        for row in conn.execute(
            "SELECT request_key FROM events ORDER BY container_id"
        )
    ]
    conn.close()
    assert keys == [f"bulk-{token}-{N1}", f"bulk-{token}-{N2}"]

    board = client.get("/", follow_redirects=True).text
    assert board.count("TR-204") >= 2


def test_bulk_replay_same_token_creates_no_duplicates(tmp_path):
    app, client = make_client(tmp_path)
    add_container(app, N1)
    add_container(app, N2)
    csrf, token, _ = board_form(client)
    payload = {
        "csrf": csrf,
        "bulk_token": token,
        "action": "assign",
        "number": [N1, N2],
        "occurred_at": "2026-12-10T10:00",
        "trip": "TR-204",
    }
    client.post("/containers/bulk", data=payload, follow_redirects=False)
    response = client.post("/containers/bulk", data=payload, follow_redirects=False)
    assert "bulk_saved=2" in response.headers["location"]
    assert event_count(app, "ASSIGNED") == 2


def test_bulk_row_error_does_not_cancel_others(tmp_path):
    app, client = make_client(tmp_path)
    add_container(app, N1)
    add_container(app, N2)
    csrf, token, _ = board_form(client)
    client.post(
        "/containers/bulk",
        data={
            "csrf": csrf,
            "bulk_token": token,
            "action": "assign",
            "number": [N1],
            "occurred_at": "2026-12-10T10:00",
            "trip": "TR-204",
        },
        follow_redirects=False,
    )
    csrf, token, _ = board_form(client)
    response = client.post(
        "/containers/bulk",
        data={
            "csrf": csrf,
            "bulk_token": token,
            "action": "assign",
            "number": [N1, N2, N3],
            "occurred_at": "2026-12-10T11:00",
            "trip": "TR-300",
        },
        follow_redirects=False,
    )
    assert "bulk_saved=1" in response.headers["location"]
    assert "bulk_failed=2" in response.headers["location"]
    report = client.get(response.headers["location"]).text
    assert "записано 1, отклонено 2" in report
    assert N1 in report
    assert N3 in report
    assert event_count(app, "ASSIGNED") == 2


def test_bulk_arrived_records_terminal(tmp_path):
    app, client = make_client(tmp_path)
    add_container(app, N1)
    add_container(app, N2)
    csrf, token, _ = board_form(client)
    response = client.post(
        "/containers/bulk",
        data={
            "csrf": csrf,
            "bulk_token": token,
            "action": "arrived",
            "number": [N1, N2],
            "occurred_at": "2026-12-10T08:00",
            "location": "Терминал Север",
            "load": "empty",
            "condition": "ok",
        },
        follow_redirects=False,
    )
    assert "bulk_saved=2" in response.headers["location"]
    assert event_count(app, "ARRIVED") == 2
    board = client.get("/").text
    assert board.count("Терминал Север") >= 2


def test_bulk_forbidden_for_other_roles_and_bad_csrf(tmp_path):
    app, client = make_client(tmp_path, role="manager")
    html = client.get("/").text
    assert "/containers/bulk" not in html
    csrf = html.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    response = client.post(
        "/containers/bulk",
        data={
            "csrf": csrf,
            "bulk_token": "t",
            "action": "assign",
            "number": [N1],
            "occurred_at": "2026-12-10T10:00",
            "trip": "TR-204",
        },
    )
    assert response.status_code == 403

    app2, client2 = make_client(tmp_path / "second")
    add_container(app2, N1)
    response = client2.post(
        "/containers/bulk",
        data={
            "csrf": "неверный",
            "bulk_token": "t",
            "action": "assign",
            "number": [N1],
            "occurred_at": "2026-12-10T10:00",
            "trip": "TR-204",
        },
    )
    assert response.status_code == 403
    assert event_count(app2) == 0


def test_bulk_unknown_action_rejected(tmp_path):
    app, client = make_client(tmp_path)
    add_container(app, N1)
    csrf, token, _ = board_form(client)
    response = client.post(
        "/containers/bulk",
        data={
            "csrf": csrf,
            "bulk_token": token,
            "action": "delete",
            "number": [N1],
            "occurred_at": "2026-12-10T10:00",
        },
    )
    assert response.status_code == 400
    assert event_count(app) == 0
