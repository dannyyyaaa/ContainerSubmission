"""Мобильная пагинация: меньший размер страницы по User-Agent на доске и в предпросмотре."""
import io
import sqlite3

from fastapi.testclient import TestClient
from openpyxl import Workbook

from app import imports, iso
from app.main import create_app
from tools.accounts import create_accounts

MOBILE_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Mobile/15E148 Safari/604.1"
)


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


def make_number(prefix10):
    return prefix10 + str(iso.expected_check_digit(prefix10))


def add_containers(app, count=12):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    for index in range(count):
        number = make_number(f"CSQU30{index:04d}")
        conn.execute(
            "INSERT INTO containers (number, type, created_at) VALUES (?, ?, ?)",
            (number, "40HC", "2026-12-01T00:00:00Z"),
        )
    conn.commit()
    conn.close()


def numbers_xlsx(count=25) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["Номер", "Тип"])
    for index in range(count):
        ws.append([make_number(f"CSQU30{index:04d}"), "22G1"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_page_size_for_user_agent():
    assert imports.page_size_for(MOBILE_UA) == imports.MOBILE_PAGE_SIZE
    mobile_user_agents = (
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 Chrome/120.0 Safari/537.36",
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
        "Mozilla/5.0 (iPod touch; CPU iPhone OS 16_0 like Mac OS X) AppleWebKit/605.1.15",
        "Mozilla/5.0 (iPad; CPU OS 17_0 like Mac OS X) AppleWebKit/605.1.15",
        "MOZILLA/5.0 (LINUX; ANDROID 13) APPLEWEBKIT/537.36 CHROME/119.0",
        "Opera/9.80 (J2ME/MIDP; Opera Mini/9.80 (S60; SymbOS; Opera Mobi/23.348; U; en) Presto/2.5.25 Version/10.54",
    )
    for user_agent in mobile_user_agents:
        assert imports.page_size_for(user_agent) == imports.MOBILE_PAGE_SIZE
    assert imports.page_size_for("Mozilla/5.0 (Windows NT 10.0)") == imports.PAGE_SIZE
    assert imports.page_size_for(None) == imports.PAGE_SIZE
    assert 8 <= imports.MOBILE_PAGE_SIZE <= 10


def test_board_mobile_pagination(tmp_path):
    app, client = make_client(tmp_path)
    add_containers(app, 12)

    desktop = client.get("/").text
    assert desktop.count("number-link") == 12

    mobile = client.get("/", headers={"user-agent": MOBILE_UA}).text
    assert mobile.count("number-link") == 10

    page2 = client.get(
        "/?page=2", headers={"user-agent": MOBILE_UA}
    ).text
    assert page2.count("number-link") == 2

    desktop_page2 = client.get("/?page=2").text
    assert desktop_page2.count("number-link") == 0


def test_import_preview_mobile_pagination(tmp_path):
    app, client = make_client(tmp_path)
    html = client.get("/import").text
    csrf = html.split('name="csrf" value="', 1)[1].split('"', 1)[0]
    resp = client.post(
        "/imports/preview",
        data={"csrf": csrf, "profile": "registry"},
        files={"file": ("demo.xlsx", numbers_xlsx(), "application/octet-stream")},
        follow_redirects=False,
    )
    assert resp.status_code == 303
    preview_url = resp.headers["location"]

    desktop = client.get(preview_url).text
    assert desktop.count("<tr>") == 0 or "25" in desktop

    mobile = client.get(preview_url, headers={"user-agent": MOBILE_UA}).text
    mobile_rows = mobile.count('data-label="Ввод"')
    assert mobile_rows == 10

    mobile_page3 = client.get(
        preview_url + "?page=3", headers={"user-agent": MOBILE_UA}
    ).text
    assert mobile_page3.count('data-label="Ввод"') == 5

    desktop_page = client.get(preview_url).text
    assert desktop_page.count('data-label="Ввод"') == 25


def test_mobile_viewport_present(tmp_path):
    """Ширина 390 px опирается на viewport в базовом шаблоне."""
    _, client = make_client(tmp_path)
    html = client.get("/", headers={"user-agent": MOBILE_UA}).text
    assert 'name="viewport" content="width=device-width, initial-scale=1"' in html
