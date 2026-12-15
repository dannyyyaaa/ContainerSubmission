"""Светлая дизайн-система и KPI-панель парка на доске."""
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
NUMBER = "CSQU3054383"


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


def stat(html, key):
    marker = f'data-stat="{key}"'
    return int(html.split(marker, 1)[1].split(">", 1)[1].split("<", 1)[0])


def import_demo(client):
    html = client.get("/import").text
    csrf = html.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    page = client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    import_id = int(re.search(r"импорта №(\d+)", page).group(1))
    client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})
    return csrf


def test_light_theme_css():
    assert "--bg: #f4f4f5" in CSS
    assert "--surface: #ffffff" in CSS
    assert ".stat" in CSS
    assert ".stats" in CSS
    # тёмная тема, стеклянные панели и анимации запрещены заданием
    assert "#070c16" not in CSS
    assert "backdrop-filter" not in CSS
    assert "@keyframes" not in CSS
    assert "transition" not in CSS
    # прежние гарантии задачи 20 сохранены
    assert "min-height: 44px" in CSS
    assert ":focus-visible" in CSS
    assert "@media (max-width: 480px)" in CSS
    assert "max-width: 1100px" in CSS


def test_stats_panel_counts(tmp_path):
    client = make_client(tmp_path)
    import_demo(client)
    html = client.get("/").text
    assert 'class="stats"' in html
    assert stat(html, "total") == 8
    assert stat(html, "unknown") == 8
    assert stat(html, "idle") == 0
    assert stat(html, "in_use") == 0


def test_stats_reflect_events(tmp_path):
    client = make_client(tmp_path)
    csrf = import_demo(client)
    r = client.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED", "occurred_at": "2026-12-01T08:00",
            "csrf": csrf, "request_key": "kpi-arr",
            "location": "Терминал Север", "load": "empty", "condition": "ok",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303
    html = client.get("/").text
    assert stat(html, "idle") == 1
    assert stat(html, "unknown") == 7


def test_stats_cover_whole_park_when_searching(tmp_path):
    """Поиск по номеру фильтрует таблицу, но показатели — по всему парку."""
    client = make_client(tmp_path)
    import_demo(client)
    html = client.get("/", params={"q": NUMBER}).text
    assert stat(html, "total") == 8
    assert html.count('class="container-item"') == 1


def test_stats_links_are_filters(tmp_path):
    client = make_client(tmp_path)
    import_demo(client)
    html = client.get("/").text
    for href in ("/?status=in_use", "/?status=idle", "/?status=repair",
                 "/?status=damaged", "/?status=unknown"):
        assert f'href="{href}"' in html


def test_login_page_brand(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    client = TestClient(app)
    html = client.get("/login").text
    assert 'class="login-wrap"' in html
    assert 'class="brand-mark"' in html
    assert "Где мой контейнер?" in html
