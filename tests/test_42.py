"""Пункт 7: глобальный поиск контейнера в шапке."""
import sqlite3

from fastapi.testclient import TestClient

from app import iso
from app.main import create_app
from tools.accounts import create_accounts


def make_number(prefix10):
    return prefix10 + str(iso.expected_check_digit(prefix10))


NUMBER = make_number("CSQU305438")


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


def test_header_has_search_form(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_container(app, NUMBER)
    html = client.get("/").text
    assert 'action="/search"' in html
    assert 'name="number"' in html
    card = client.get(f"/containers/{NUMBER}").text
    assert 'action="/search"' in card


def test_exact_match_redirects_to_card(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_container(app, NUMBER)
    response = client.get(
        "/search", params={"number": NUMBER}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/containers/{NUMBER}"


def test_search_normalizes_input(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_container(app, NUMBER)
    raw = f"  {NUMBER[:4].lower()}-{NUMBER[4:]}  "
    response = client.get(
        "/search", params={"number": raw}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/containers/{NUMBER}"


def test_no_match_redirects_to_board_query(tmp_path):
    app, client, _ = make_client(tmp_path)
    add_container(app, NUMBER)
    response = client.get(
        "/search", params={"number": "MSCU0000000"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"].startswith("/?q=")
    board = client.get(response.headers["location"]).text
    assert "MSCU0000000" in board


def test_empty_search_goes_to_board(tmp_path):
    app, client, _ = make_client(tmp_path)
    response = client.get("/search", params={"number": " "}, follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"].startswith("/?q=")


def test_search_requires_login(tmp_path):
    app, client, _ = make_client(tmp_path)
    anon = TestClient(app)
    response = anon.get(
        "/search", params={"number": NUMBER}, follow_redirects=False
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
