"""Задача 20: адаптивный интерфейс, состояния, пример на импорте, offline.html."""
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
CSS = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def make_client(tmp_path, role="dispatcher"):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": role, "password": passwords[role]},
        follow_redirects=False,
    )
    return client


def csrf_of(client, url="/import"):
    html = client.get(url).text
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def test_buttons_and_focus_css():
    assert "min-height: 44px" in CSS
    assert ":focus-visible" in CSS
    assert "outline" in CSS


def test_responsive_css():
    assert "@media (max-width: 480px)" in CSS
    assert ".table-wrap" in CSS
    assert "max-width: 1100px" in CSS


def test_state_classes_css():
    for cls in (".ok", ".error", ".empty", ".loading"):
        assert cls in CSS


def test_index_empty_state(tmp_path):
    html = make_client(tmp_path).get("/").text
    assert 'class="empty"' in html
    assert 'role="status"' in html
    assert "Пока нет ни одного контейнера" in html


def test_login_error_state(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    response = client.post(
        "/login", data={"login": "dispatcher", "password": "неверный"}
    )
    assert response.status_code == 403
    assert 'class="error"' in response.text
    assert 'role="alert"' in response.text


def test_container_success_state(tmp_path):
    client = make_client(tmp_path)
    csrf = csrf_of(client)
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    html = client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))
    client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})
    html = client.get("/containers/CSQU3054383", params={"ok": "ARRIVED"}).text
    assert 'class="ok"' in html
    assert 'role="status"' in html


def test_import_example_download(tmp_path):
    client = make_client(tmp_path)
    page = client.get("/import").text
    assert "/import/example" in page
    assert "Скачать пример" in page
    response = client.get("/import/example")
    assert response.status_code == 200
    assert "spreadsheetml" in response.headers["content-type"]
    assert len(response.content) > 0
    assert response.content[:2] == b"PK"


def test_import_example_role_guard(tmp_path):
    manager = make_client(tmp_path, role="manager")
    assert manager.get("/import/example").status_code == 403


def test_offline_html():
    path = ROOT / "docs" / "offline.html"
    html = path.read_text(encoding="utf-8")
    assert 'lang="ru"' in html
    assert "viewport" in html
    assert "Демо, только чтение" in html
    assert "http://" not in html
    assert "https://" not in html
    assert "<script" not in html
    assert "CSQU3054383" in html
    assert "4500,00" in html
    assert "3200,00" in html
    assert "DEMO-0001" in html
    for cls in ("ok", "error", "empty", "loading"):
        assert f'class="{cls}"' in html
