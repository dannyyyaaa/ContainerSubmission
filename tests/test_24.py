"""Дефекты Д1 и Д5: права на суммы в сводке; осмотр без повреждения."""
import datetime
import io
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"
FINANCE_HIDDEN = "Финансы доступны менеджеру и бухгалтеру"


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def login(client, role, password):
    client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )
    html = client.get("/").text
    return html.split('name="csrf" value="', 1)[1].split('"', 1)[0]


def jpeg_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 30, 30)).save(buf, format="JPEG")
    return buf.getvalue()


def make_clients(tmp_path, key):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    clients = {}
    csrf = {}
    for role in ("dispatcher", "manager", "terminal", "accountant"):
        clients[role] = TestClient(app)
        csrf[role] = login(clients[role], role, passwords[role])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    from app import auth
    with pytest.MonkeyPatch.context() as mp:
        # регистрация парка раньше срезов сводки: created_at <= as_of
        mp.setattr(
            auth, "utcnow",
            lambda: datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc),
        )
        page = clients["dispatcher"].post(
            "/imports/preview",
            data={"csrf": csrf["dispatcher"]},
            files={"file": ("demo.xlsx", data, "application/octet-stream")},
        ).text
        import_id = int(re.search(r"импорта №(\d+)", page).group(1))
        clients["dispatcher"].post(
            f"/imports/{import_id}/confirm", data={"csrf": csrf["dispatcher"]}
        )
    return app, clients, csrf


def arrive(clients, csrf, key):
    response = clients["dispatcher"].post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED", "occurred_at": "2026-12-01T08:00",
            "csrf": csrf["dispatcher"], "request_key": f"{key}-arr",
            "location": "Терминал Север", "load": "empty", "condition": "ok",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text


def run_chronology(clients, csrf, key):
    """Эталон: рейс, аренда, возврат, осмотр с дефектом, ремонт за 3200."""
    arrive(clients, csrf, key)
    response = clients["dispatcher"].post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ASSIGNED", "occurred_at": "2026-12-01T08:10",
            "csrf": csrf["dispatcher"], "request_key": f"{key}-asg",
            "trip": "TR-204",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    for action, at, extra in (
        ("issue", "2026-12-01T09:00",
         {"tenant": "ООО «Демо»", "rate": "1500.00", "free_days": "2"}),
        ("return", "2026-12-05T10:00",
         {"location": "Терминал Север", "load": "empty"}),
    ):
        payload = {
            "action": action, "occurred_at": at,
            "csrf": csrf["manager"], "request_key": f"{key}-{action}",
        }
        payload.update(extra)
        response = clients["manager"].post(
            f"/containers/{NUMBER}/rent", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    response = clients["terminal"].post(
        f"/containers/{NUMBER}/inspection",
        data={
            "csrf": csrf["terminal"], "request_key": f"{key}-insp",
            "occurred_at": "2026-12-05T10:10",
            "description": "вмятина двери", "damaged": "on",
        },
        files={"photo": ("defect.jpg", jpeg_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    for action, at, extra in (
        ("start", "2026-12-05T10:20", {"contractor": "ДемоСервис"}),
        ("finish", "2026-12-05T11:00", {"cost": "3200.00"}),
    ):
        payload = {
            "action": action, "occurred_at": at,
            "csrf": csrf["terminal"], "request_key": f"{key}-{action}",
        }
        payload.update(extra)
        response = clients["terminal"].post(
            f"/containers/{NUMBER}/repair", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text


def test_summary_hides_costs_for_dispatcher_and_terminal(tmp_path):
    """Д1: суммы, стоимость ремонтов и итог скрыты в HTML и JSON ответах."""
    _app, clients, csrf = make_clients(tmp_path, "t24-a")
    run_chronology(clients, csrf, "t24-a")
    for role in ("dispatcher", "terminal"):
        html = clients[role].get(
            "/summary", params={"as_of": "2026-12-06T00:00"}
        ).text
        assert "3 200,00" not in html
        assert 'class="costs-total"' not in html
        assert 'class="cost-row"' not in html
        assert FINANCE_HIDDEN in html
        # количества и группы остаются доступны
        assert "Всего контейнеров: 8. Сумма групп: 8." in html
        assert re.search(
            r'data-group="idle".*?<td class="count">1</td>', html, re.DOTALL
        )
        # прямой запрос с Accept: application/json не раскрывает суммы
        response = clients[role].get(
            "/summary",
            params={"as_of": "2026-12-06T00:00"},
            headers={"Accept": "application/json"},
        )
        body = response.text
        assert "3200" not in body
        assert "320000" not in body


def test_summary_shows_costs_for_manager_and_accountant(tmp_path):
    """Д1: менеджер и бухгалтер видят 3200,00 и расшифровку."""
    _app, clients, csrf = make_clients(tmp_path, "t24-b")
    run_chronology(clients, csrf, "t24-b")
    for role in ("manager", "accountant"):
        html = clients[role].get(
            "/summary", params={"as_of": "2026-12-06T00:00"}
        ).text
        assert "Итого затраты на ремонт: 3 200,00 руб." in html
        assert 'class="cost-row"' in html
        assert FINANCE_HIDDEN not in html


def test_inspection_without_damage_needs_no_description_or_photo(tmp_path):
    """Д5: осмотр без дефекта с пустым описанием сохраняется, состояние не меняется."""
    app, clients, csrf = make_clients(tmp_path, "t24-c")
    arrive(clients, csrf, "t24-c")
    response = clients["terminal"].post(
        f"/containers/{NUMBER}/inspection",
        data={
            "csrf": csrf["terminal"], "request_key": "t24-c-insp",
            "occurred_at": "2026-12-01T09:00", "description": "",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    import sqlite3
    conn = sqlite3.connect(app.state.config["db_path"])
    row = conn.execute(
        "SELECT e.kind, json_extract(e.payload_json, '$.damaged'),"
        " json_extract(e.payload_json, '$.description'), i.photo_key"
        " FROM events e JOIN inspections i ON i.event_id = e.id"
        " WHERE e.kind = 'INSPECTED'"
    ).fetchone()
    conn.close()
    assert row == ("INSPECTED", 0, "", None)
    card = clients["terminal"].get(f"/containers/{NUMBER}").text
    assert "простой" in card  # состояние контейнера не изменилось


def test_inspection_with_damage_requires_description_and_photo(tmp_path):
    """Д5: дефект без описания или фото отклоняется с русским пояснением."""
    _app, clients, csrf = make_clients(tmp_path, "t24-d")
    arrive(clients, csrf, "t24-d")
    base = {
        "csrf": csrf["terminal"], "request_key": "t24-d-insp1",
        "occurred_at": "2026-12-01T09:00", "damaged": "on",
    }
    page = clients["terminal"].post(
        f"/containers/{NUMBER}/inspection", data=base
    ).text
    assert "нужно описание дефекта" in page
    page = clients["terminal"].post(
        f"/containers/{NUMBER}/inspection",
        data={**base, "request_key": "t24-d-insp2",
              "description": "вмятина двери"},
    ).text
    assert "к дефекту нужно приложить фото" in page
