"""Страница просмотра фото осмотра: оформление, возврат, права."""
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts

from test_13 import jpeg_bytes, login, post_inspection, setup_returned

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def db_rows(app, sql, params=()):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return rows


def setup_with_photo(tmp_path):
    app, passwords, terminal, csrf = setup_returned(tmp_path, key="t27")
    response = post_inspection(
        terminal, csrf, key="t27-insp",
        photo=("defect.jpg", jpeg_bytes(), "image/jpeg"),
    )
    assert response.status_code == 303, response.text
    row = db_rows(app, "SELECT id, photo_key FROM inspections")[0]
    return app, passwords, row["id"], row["photo_key"]


def test_photo_page_for_dispatcher(tmp_path):
    """Страница просмотра для диспетчера: img, обе ссылки возврата, данные."""
    app, passwords, photo_id, key = setup_with_photo(tmp_path)
    dispatcher = TestClient(app)
    login(dispatcher, "dispatcher", passwords["dispatcher"])
    page = dispatcher.get(f"/containers/{NUMBER}/photos/{photo_id}")
    assert page.status_code == 200, page.text
    assert f'src="/photos/{key}"' in page.text
    assert f'href="/containers/{NUMBER}"' in page.text
    assert f'href="/containers/{NUMBER}/inspection"' in page.text
    assert "К карточке контейнера" in page.text
    assert "К осмотру" in page.text
    assert "вмятина двери" in page.text
    assert "terminal" in page.text


def test_photo_page_forbidden_for_manager_and_accountant(tmp_path):
    """Менеджер и бухгалтер получают 403 с русским пояснением."""
    app, passwords, photo_id, key = setup_with_photo(tmp_path)
    for role in ("manager", "accountant"):
        other = TestClient(app)
        login(other, role, passwords[role])
        page = other.get(f"/containers/{NUMBER}/photos/{photo_id}")
        assert page.status_code == 403
        assert "фото" in page.text


def test_inspection_link_points_to_photo_page(tmp_path):
    """Ссылка на фото в осмотре ведёт на страницу просмотра."""
    app, passwords, photo_id, key = setup_with_photo(tmp_path)
    terminal = TestClient(app)
    login(terminal, "terminal", passwords["terminal"])
    page = terminal.get(f"/containers/{NUMBER}/inspection").text
    assert f'href="/containers/{NUMBER}/photos/{photo_id}"' in page
    assert f'href="/photos/{key}"' not in page


def test_photo_page_unknown_id_is_404(tmp_path):
    """Чужой или несуществующий идентификатор фото: 404."""
    app, passwords, photo_id, key = setup_with_photo(tmp_path)
    terminal = TestClient(app)
    login(terminal, "terminal", passwords["terminal"])
    assert terminal.get(f"/containers/{NUMBER}/photos/{photo_id + 100}").status_code == 404
