"""Задача 08: POST /imports/{id}/confirm, поиск и пагинация списка."""
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import auth, db, events
from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def make_client(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    return app, passwords, client


def login(client, role, password):
    client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )
    html = client.get("/import").text
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def preview(client, csrf, filename, data):
    return client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": (filename, data, "application/octet-stream")},
    )


def preview_and_confirm(client, csrf, data, filename="demo.xlsx"):
    html = preview(client, csrf, filename, data).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))
    response = client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})
    return import_id, response


def containers_count(db_path):
    conn = sqlite3.connect(str(db_path))
    count = conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0]
    conn.close()
    return count


def demo_bytes():
    return (ROOT / "fixtures" / "demo.xlsx").read_bytes()


def test_confirm_creates_8_then_0(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    db_path = app.state.config["db_path"]

    _import_id, response = preview_and_confirm(client, csrf, demo_bytes())
    assert response.status_code == 200
    assert "Создано карточек: 8" in response.text
    assert containers_count(db_path) == 8

    # повтор того же пакета безопасен: 0 новых
    import_id = int(re.search(r"импорта №(\d+)", response.text).group(1))
    again = client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})
    assert again.status_code == 200
    assert "Создано карточек: 0" in again.text
    assert containers_count(db_path) == 8


def test_new_import_same_file_creates_0(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    db_path = app.state.config["db_path"]

    preview_and_confirm(client, csrf, demo_bytes())
    assert containers_count(db_path) == 8

    _id, response = preview_and_confirm(client, csrf, demo_bytes())
    assert "Создано карточек: 0" in response.text
    assert containers_count(db_path) == 8


def test_foreign_owner_cannot_confirm(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    html = preview(client, csrf, "demo.xlsx", demo_bytes()).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))

    # второй диспетчер — не владелец пакета
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    other_password = "other-secret-123"
    conn.execute(
        "INSERT INTO users (login, password_hash, role) VALUES (?, ?, ?)",
        ("dispatcher2", auth.hash_password(other_password), "dispatcher"),
    )
    conn.commit()
    conn.close()

    other = TestClient(app)
    other_csrf = login(other, "dispatcher2", other_password)
    assert other.get(f"/imports/{import_id}").status_code == 403
    response = other.post(f"/imports/{import_id}/confirm", data={"csrf": other_csrf})
    assert response.status_code == 403
    assert containers_count(app.state.config["db_path"]) == 0


def test_confirm_role_and_csrf_rejected(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    html = preview(client, csrf, "demo.xlsx", demo_bytes()).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))

    assert client.post(
        f"/imports/{import_id}/confirm", data={"csrf": "поддельный"}
    ).status_code == 403

    manager = TestClient(app)
    manager.post(
        "/login",
        data={"login": "manager", "password": passwords["manager"]},
        follow_redirects=False,
    )
    assert manager.post(
        f"/imports/{import_id}/confirm", data={"csrf": "любой"}
    ).status_code == 403
    assert containers_count(app.state.config["db_path"]) == 0


def test_search_by_normalized_number(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    preview_and_confirm(client, csrf, demo_bytes())

    response = client.get("/", params={"q": "csqu 3054-383"})
    assert response.status_code == 200
    assert "CSQU3054383" in response.text
    assert "Найдено: 1" in response.text


def test_pagination_50(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    large = (ROOT / "fixtures" / "large.xlsx").read_bytes()
    preview_and_confirm(client, csrf, large, filename="large.xlsx")

    page1 = client.get("/").text
    assert page1.count('class="container-item"') == 50
    assert "Вперёд" in page1

    page2 = client.get("/", params={"page": 2}).text
    assert page2.count('class="container-item"') == 50
    assert "Назад" in page2

    last = client.get("/", params={"page": 20}).text
    assert last.count('class="container-item"') == 50
    assert "Вперёд" not in last

    conn = db.connect(app.state.config["db_path"])
    try:
        actor = conn.execute(
            "SELECT id FROM users WHERE login = 'dispatcher'"
        ).fetchone()["id"]
        ids = [row["id"] for row in conn.execute(
            "SELECT id FROM containers ORDER BY id LIMIT 51"
        ).fetchall()]
        with db.operation(conn):
            for container_id in ids:
                events.append(
                    conn, container_id, "ARRIVED", "2026-12-01T05:00:00Z", actor,
                    {"location": "A&B", "load": "empty", "condition": "ok"},
                )
    finally:
        conn.close()
    encoded = client.get("/", params={"location": "A&B"}).text
    assert "location=A%26B" in encoded and "page=2" in encoded
    assert "location=A&B" not in encoded
