"""Финальная приёмка: шаблоны, мобильный маршрут, файл жюри и туннель."""
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

from app.main import create_app
from test_44 import add_charge, make_client as make_statement_client
from test_46 import add_containers, make_client as make_mobile_client
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]


def independent_digit(prefix10: str) -> int:
    letter_values = (
        10, 12, 13, 14, 15, 16, 17, 18, 19, 20, 21, 23, 24,
        25, 26, 27, 28, 29, 30, 31, 32, 34, 35, 36, 37, 38,
    )
    values = [
        int(char) if char.isdigit() else letter_values[ord(char) - ord("A")]
        for char in prefix10
    ]
    return sum(value * 2**index for index, value in enumerate(values)) % 11 % 10


def test_login_has_local_icon_manifest_and_theme(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "login"})
    client = TestClient(app)
    response = client.get("/login")
    assert response.status_code == 200
    assert '<link rel="icon" href="/static/icon.svg" type="image/svg+xml">' in response.text
    assert '<link rel="manifest" href="/static/manifest.webmanifest">' in response.text
    assert '<meta name="theme-color" content="#1f4e79">' in response.text
    assert client.get("/static/icon.svg").status_code == 200
    assert client.get("/static/manifest.webmanifest").status_code == 200


def test_statement_does_not_add_outer_guillemets(tmp_path):
    app, client, _ = make_statement_client(tmp_path)
    tenant = "ООО «Демо»"
    add_charge(app, tenant=tenant)
    response = client.get(
        "/documents/statement",
        params={
            "tenant": tenant,
            "period_from": "2026-12-01",
            "period_to": "2026-12-31",
        },
    )
    assert response.status_code == 200
    assert "<h2>Начисления арендатора ООО «Демо», 01.12.2026 — 31.12.2026</h2>" in response.text
    assert "арендатора «ООО" not in response.text


def test_board_route_for_android_user_agent_without_mobile_token(tmp_path):
    app, client = make_mobile_client(tmp_path)
    add_containers(app, 12)
    user_agent = (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) "
        "AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
    )
    assert "Mobile" not in user_agent
    first = client.get("/", headers={"User-Agent": user_agent})
    second = client.get("/?page=2", headers={"User-Agent": user_agent})
    assert first.status_code == 200
    assert first.text.count('class="mono number-link"') == 10
    assert second.status_code == 200
    assert second.text.count('class="mono number-link"') == 2


def test_jury_workbook_matches_independent_expected_and_imports(tmp_path):
    expected = json.loads((ROOT / "fixtures" / "jury_expected.json").read_text(encoding="utf-8"))
    path = tmp_path / "jury.xlsx"
    subprocess.run(
        [sys.executable, "-m", "tools.jury", "--out", str(path)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        assert workbook.active["A1"].value == "Номер"
        assert workbook.active["B1"].value == "Тип"
        values = list(workbook.active.iter_rows(min_row=2, max_col=2, values_only=True))
    finally:
        workbook.close()
    assert len(values) == 32
    normalized = [re.sub(r"[ -]", "", row[0]).upper() for row in values]
    assert len(set(normalized[:30])) == 30
    assert all(independent_digit(number[:10]) == int(number[10]) for number in normalized[:30])
    assert independent_digit(normalized[30][:10]) != int(normalized[30][10])
    assert normalized[31] == normalized[0]
    assert [expected["rows"][str(index)] for index in range(2, 34)] == ["OK"] * 30 + [
        "CHECK_DIGIT", "DUPLICATE"
    ]

    app = create_app({"env": "test", "data_dir": tmp_path / "jury-data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
    )
    csrf = client.get("/import").text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    preview = client.post(
        "/imports/preview",
        data={"csrf": csrf, "profile": "auto"},
        files={"file": ("jury.xlsx", path.read_bytes(), "application/octet-stream")},
        follow_redirects=False,
    )
    assert preview.status_code == 303
    confirmed = client.post(
        preview.headers["location"] + "/confirm",
        data={"csrf": csrf},
        follow_redirects=False,
    )
    assert confirmed.status_code == 303
    assert confirmed.headers["location"].endswith("?created=30")
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    try:
        assert conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0] == 30
    finally:
        conn.close()


def test_tunnel_host_static_secure_cookie_and_relative_redirect(tmp_path):
    app = create_app({
        "env": "test",
        "data_dir": tmp_path / "tunnel",
        "allowed_hosts": "demo.example.test",
        "cookie_secure": "1",
    })
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app, base_url="https://demo.example.test")
    proxy_headers = {
        "X-Forwarded-Proto": "https",
        "X-Forwarded-Host": "demo.example.test",
    }
    assert client.get("/health", headers=proxy_headers).json() == {"ok": True}
    assert client.get("/static/icon.svg", headers=proxy_headers).status_code == 200
    response = client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
        headers=proxy_headers,
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/"
    cookie = response.headers["set-cookie"].lower()
    assert "secure" in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert client.get("/", headers=proxy_headers).status_code == 200
    rejected = TestClient(app, base_url="https://untrusted.example.test")
    assert rejected.get("/health").status_code == 400


def test_cross_origin_tunnel_keeps_cors_and_csrf(tmp_path):
    origin = "https://space.example"
    app = create_app({
        "env": "test",
        "data_dir": tmp_path / "cors",
        "allowed_hosts": ["demo.example.test"],
        "allowed_origins": [origin],
        "cookie_secure": True,
    })
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app, base_url="https://demo.example.test")
    preflight = client.options(
        "/imports/preview",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-csrf-token",
        },
    )
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == origin
    assert preflight.headers["access-control-allow-credentials"] == "true"
    login = client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
        headers={"Origin": origin},
        follow_redirects=False,
    )
    assert login.status_code == 303
    cookie = login.headers["set-cookie"].lower()
    assert "secure" in cookie
    assert "samesite=none" in cookie
    page = client.get("/", headers={"Origin": origin})
    csrf = page.text.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    rejected = client.post(
        "/logout",
        data={"csrf": "wrong"},
        headers={"Origin": origin},
        follow_redirects=False,
    )
    assert rejected.status_code == 403
    logout = client.post(
        "/logout",
        data={"csrf": csrf},
        headers={"Origin": origin},
        follow_redirects=False,
    )
    assert logout.status_code == 303
    assert logout.headers["location"] == "/login"
    assert logout.headers["access-control-allow-origin"] == origin
    static = client.get("/static/icon.svg", headers={"Origin": origin})
    assert static.status_code == 200
    assert static.headers["access-control-allow-origin"] == origin
    disallowed = client.options(
        "/login",
        headers={
            "Origin": "https://other.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert disallowed.status_code == 400
    assert "access-control-allow-origin" not in disallowed.headers


def test_cross_origin_mode_requires_exact_origins_and_secure_cookie(tmp_path):
    with pytest.raises(ValueError, match="APP_COOKIE_SECURE"):
        create_app({
            "env": "test",
            "data_dir": tmp_path / "insecure",
            "allowed_origins": ["https://space.example"],
        })
    with pytest.raises(ValueError, match="APP_ALLOWED_ORIGINS"):
        create_app({
            "env": "test",
            "data_dir": tmp_path / "wildcard",
            "allowed_origins": ["*"],
            "cookie_secure": True,
        })
