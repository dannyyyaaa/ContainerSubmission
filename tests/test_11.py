"""Задача 11: выдача и возврат аренды менеджером."""
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def make_client(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    return app, passwords, TestClient(app)


def login(client, role, password):
    client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )
    html = client.get("/").text
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def import_demo(client, csrf):
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    html = client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))
    client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})


def post_event(client, kind, at, csrf, **fields):
    data = {
        "kind": kind,
        "occurred_at": at,
        "csrf": csrf,
        "request_key": f"test-{kind}-{at}",
    }
    data.update(fields)
    return client.post(
        f"/containers/{NUMBER}/events", data=data, follow_redirects=False
    )


def post_rent(client, action, at, csrf, key, **fields):
    data = {
        "action": action,
        "occurred_at": at,
        "csrf": csrf,
        "request_key": key,
    }
    data.update(fields)
    return client.post(
        f"/containers/{NUMBER}/rent", data=data, follow_redirects=False
    )


def setup_assigned(tmp_path):
    """Импорт демо, прибытие и рейс TR-204 от диспетчера; вход менеджера."""
    app, passwords, client = make_client(tmp_path)
    csrf_d = login(client, "dispatcher", passwords["dispatcher"])
    import_demo(client, csrf_d)
    post_event(
        client, "ARRIVED", "2026-12-01T08:00", csrf_d,
        location="Терминал Север", load="empty", condition="ok",
    )
    post_event(client, "ASSIGNED", "2026-12-01T08:10", csrf_d, trip="TR-204")
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    return app, passwords, manager, csrf_m


def issue(client, csrf, key="issue-1", at="2026-12-01T09:00", **overrides):
    fields = {
        "tenant": "ООО «Демо»",
        "rate": "1500.00",
        "free_days": "2",
        "reason": "выдача",
    }
    fields.update(overrides)
    return post_rent(client, "issue", at, csrf, key, **fields)


def returned_ok(client, csrf, key="return-1", at="2026-12-05T10:00", **overrides):
    fields = {"location": "Терминал Север", "load": "empty"}
    fields.update(overrides)
    return post_rent(client, "return", at, csrf, key, **fields)


def count_events(app, kind):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    count = conn.execute(
        "SELECT COUNT(*) FROM events WHERE kind = ?", (kind,)
    ).fetchone()[0]
    conn.close()
    return count


def test_issue_keeps_trip_and_terms(tmp_path):
    app, _pw, client, csrf = setup_assigned(tmp_path)
    response = issue(client, csrf)
    assert response.status_code == 303
    assert "ok=ISSUED" in response.headers["location"]
    card = client.get(response.headers["location"]).text
    assert "ООО «Демо»" in card  # арендатор из условий ISSUED
    assert "рейс TR-204" in card  # выдача сохраняет рейс
    assert "в работе" in card
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    row = conn.execute(
        "SELECT payload_json FROM events WHERE kind = 'ISSUED'"
    ).fetchone()
    conn.close()
    assert '"rate_kop": 150000' in row[0]
    assert '"free_days": 2' in row[0]
    assert "ООО «Демо»" in row[0]


def test_return_closes_rent_and_trip_hands_off_inspection(tmp_path):
    _app, _pw, client, csrf = setup_assigned(tmp_path)
    assert issue(client, csrf).status_code == 303
    response = returned_ok(client, csrf)
    assert response.status_code == 303
    assert "ok=RETURNED" in response.headers["location"]
    card = client.get(response.headers["location"]).text
    assert "Рейс: —" in card
    assert "простой" in card
    assert f'href="/containers/{NUMBER}/inspection"' not in card
    assert "Осмотр выполняет сотрудник терминала" in card


def test_second_issue_rejected(tmp_path):
    _app, _pw, client, csrf = setup_assigned(tmp_path)
    assert issue(client, csrf).status_code == 303
    response = issue(client, csrf, key="issue-2", at="2026-12-02T09:00")
    assert response.status_code == 200
    assert "вторая открытая аренда запрещена" in response.text
    assert count_events(_app, "ISSUED") == 1


def test_backward_dates_rejected(tmp_path):
    _app, _pw, client, csrf = setup_assigned(tmp_path)
    assert issue(client, csrf).status_code == 303
    response = returned_ok(client, csrf, at="2026-11-30T10:00")
    assert response.status_code == 200
    assert "поздний ввод" in response.text
    assert count_events(_app, "RETURNED") == 0


def test_empty_tenant_rejected(tmp_path):
    _app, _pw, client, csrf = setup_assigned(tmp_path)
    response = issue(client, csrf, tenant="   ")
    assert response.status_code == 200
    assert "tenant" in response.text
    assert count_events(_app, "ISSUED") == 0


def test_negative_rate_rejected(tmp_path):
    _app, _pw, client, csrf = setup_assigned(tmp_path)
    response = issue(client, csrf, rate="-1")
    assert response.status_code == 200
    assert "отрицательной" in response.text
    assert count_events(_app, "ISSUED") == 0


def test_other_role_forbidden(tmp_path):
    app, passwords, client, csrf_m = setup_assigned(tmp_path)
    dispatcher = TestClient(app)
    login(dispatcher, "dispatcher", passwords["dispatcher"])
    response = post_rent(
        dispatcher,
        "issue",
        "2026-12-01T09:00",
        login(dispatcher, "dispatcher", passwords["dispatcher"]),
        "rent-other-role",
        tenant="ООО «Демо»",
        rate="100",
        free_days="0",
    )
    assert response.status_code == 403
    assert count_events(app, "ISSUED") == 0
    # неверный CSRF менеджера
    bad = post_rent(
        client,
        "issue",
        "2026-12-01T09:00",
        "неверный-токен",
        "rent-bad-csrf",
        tenant="ООО «Демо»",
        rate="100",
        free_days="0",
    )
    assert bad.status_code == 403
    assert count_events(app, "ISSUED") == 0


def test_form_resubmit_idempotent(tmp_path):
    app, _pw, client, csrf = setup_assigned(tmp_path)
    first = issue(client, csrf, key="issue-replay")
    assert first.status_code == 303
    second = issue(client, csrf, key="issue-replay")
    assert second.status_code == 303  # тот же ключ и тело — прежний результат
    assert count_events(app, "ISSUED") == 1
    # тот же ключ с другим телом — конфликт
    conflict = issue(client, csrf, key="issue-replay", rate="2000")
    assert conflict.status_code == 409
    assert count_events(app, "ISSUED") == 1
