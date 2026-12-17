"""Задача 14: ремонт из осмотра — старт, завершение, сумма и связи."""
import io
import re
import sqlite3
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
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def jpeg_bytes():
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 30, 30)).save(buf, format="JPEG")
    return buf.getvalue()


def setup_arrived(tmp_path, key="t14"):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    dispatcher = TestClient(app)
    csrf_d = login(dispatcher, "dispatcher", passwords["dispatcher"])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    html = dispatcher.post(
        "/imports/preview",
        data={"csrf": csrf_d},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))
    dispatcher.post(f"/imports/{import_id}/confirm", data={"csrf": csrf_d})
    arrived = dispatcher.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED",
            "occurred_at": "2026-12-01T08:00",
            "csrf": csrf_d,
            "request_key": f"{key}-arrived",
            "location": "Терминал Север",
            "load": "empty",
            "condition": "ok",
        },
        follow_redirects=False,
    )
    assert arrived.status_code == 303, arrived.text
    terminal = TestClient(app)
    csrf_t = login(terminal, "terminal", passwords["terminal"])
    return app, passwords, dispatcher, csrf_d, terminal, csrf_t


def setup_damaged(tmp_path, key="t14"):
    """Парк: прибытие, выдача, возврат, осмотр с дефектом и фото."""
    app, passwords, dispatcher, csrf_d, terminal, csrf_t = setup_arrived(
        tmp_path, key
    )
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    for action, at, extra in (
        ("issue", "2026-12-01T09:00",
         {"tenant": "ООО «Демо»", "rate": "1500.00", "free_days": "2"}),
        ("return", "2026-12-05T10:00",
         {"location": "Терминал Север", "load": "empty"}),
    ):
        payload = {
            "action": action,
            "occurred_at": at,
            "csrf": csrf_m,
            "request_key": f"{key}-{action}",
        }
        payload.update(extra)
        response = manager.post(
            f"/containers/{NUMBER}/rent", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    response = terminal.post(
        f"/containers/{NUMBER}/inspection",
        data={
            "csrf": csrf_t,
            "request_key": f"{key}-insp",
            "occurred_at": "2026-12-05T10:10",
            "description": "вмятина двери",
            "damaged": "on",
        },
        files={"photo": ("defect.jpg", jpeg_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return app, passwords, terminal, csrf_t


def post_repair(client, csrf, action, key, at, **extra):
    data = {
        "action": action,
        "occurred_at": at,
        "csrf": csrf,
        "request_key": key,
    }
    data.update(extra)
    return client.post(
        f"/containers/{NUMBER}/repair", data=data, follow_redirects=False
    )


def db_rows(app, sql, params=()):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return rows


def start_ok(client, csrf, key="t14-start"):
    response = post_repair(
        client, csrf, "start", key, "2026-12-05T10:20",
        contractor="ДемоСервис",
    )
    assert response.status_code == 303, response.text
    return response


@pytest.mark.parametrize("assigned", [False, True], ids=["idle", "in_work"])
def test_unplanned_inspection_and_repair_from_idle_or_work(tmp_path, assigned):
    key = f"t14-unplanned-{assigned}"
    app, passwords, dispatcher, csrf_d, client, csrf = setup_arrived(tmp_path, key)
    if assigned:
        response = dispatcher.post(
            f"/containers/{NUMBER}/events",
            data={
                "kind": "ASSIGNED",
                "occurred_at": "2026-12-01T08:10",
                "csrf": csrf_d,
                "request_key": f"{key}-assigned",
                "trip": "TR-204",
            },
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
    card = client.get(f"/containers/{NUMBER}").text
    assert f'href="/containers/{NUMBER}/inspection"' in card
    assert "Осмотр станет доступен" not in card
    inspected = client.post(
        f"/containers/{NUMBER}/inspection",
        data={
            "csrf": csrf,
            "request_key": f"{key}-inspection",
            "occurred_at": "2026-12-01T08:20",
            "description": "вмятина двери",
            "damaged": "on",
        },
        files={"photo": ("defect.jpg", jpeg_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert inspected.status_code == 303, inspected.text
    started = post_repair(
        client, csrf, "start", f"{key}-start", "2026-12-01T08:30",
        contractor="ДемоСервис",
    )
    assert started.status_code == 303, started.text
    assert "ремонт открыт" in client.get(f"/containers/{NUMBER}").text


def test_unplanned_repair_during_rent_requires_return(tmp_path):
    app, passwords, dispatcher, csrf_d, client, csrf = setup_arrived(
        tmp_path, "t14-unplanned-rent"
    )
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    issued = manager.post(
        f"/containers/{NUMBER}/rent",
        data={
            "action": "issue",
            "occurred_at": "2026-12-01T09:00",
            "csrf": csrf_m,
            "request_key": "t14-unplanned-rent-issue",
            "tenant": "ООО «Демо»",
            "rate": "1500.00",
            "free_days": "0",
        },
        follow_redirects=False,
    )
    assert issued.status_code == 303, issued.text
    assert f'href="/containers/{NUMBER}/inspection"' in client.get(
        f"/containers/{NUMBER}"
    ).text
    inspected = client.post(
        f"/containers/{NUMBER}/inspection",
        data={
            "csrf": csrf,
            "request_key": "t14-unplanned-rent-inspection",
            "occurred_at": "2026-12-01T09:10",
            "description": "вмятина двери",
            "damaged": "on",
        },
        files={"photo": ("defect.jpg", jpeg_bytes(), "image/jpeg")},
        follow_redirects=False,
    )
    assert inspected.status_code == 303, inspected.text
    denied = post_repair(
        client, csrf, "start", "t14-unplanned-rent-denied",
        "2026-12-01T09:20", contractor="ДемоСервис",
    )
    assert denied.status_code == 200
    assert "ремонт контейнера в аренде" in denied.text
    assert "оформить возврат из аренды" in client.get(
        f"/containers/{NUMBER}"
    ).text
    returned = manager.post(
        f"/containers/{NUMBER}/rent",
        data={
            "action": "return",
            "occurred_at": "2026-12-01T09:30",
            "csrf": csrf_m,
            "request_key": "t14-unplanned-rent-return",
            "location": "Терминал Север",
            "load": "empty",
        },
        follow_redirects=False,
    )
    assert returned.status_code == 303, returned.text
    started = post_repair(
        client, csrf, "start", "t14-unplanned-rent-start",
        "2026-12-01T09:40", contractor="ДемоСервис",
    )
    assert started.status_code == 303, started.text


def test_repair_flow_links_and_320000(tmp_path):
    """Старт виден в карточке, завершение 3200 руб. = 320000 коп., связи в repairs."""
    app, passwords, client, csrf = setup_damaged(tmp_path)
    start_ok(client, csrf)
    html = client.get(f"/containers/{NUMBER}").text
    assert "в ремонте" in html
    assert "ДемоСервис" in html
    assert "ремонт открыт" in html
    finish = post_repair(
        client, csrf, "finish", "t14-fin", "2026-12-05T11:00", cost="3200.00"
    )
    assert finish.status_code == 303, finish.text
    html = client.get(f"/containers/{NUMBER}").text
    assert "3 200,00" not in html  # терминал не видит финансовые детали
    assert "исправен" in html
    assert "простой" in html
    manager = TestClient(app)
    login(manager, "manager", passwords["manager"])
    card_m = manager.get(f"/containers/{NUMBER}").text
    assert "3 200,00" in card_m  # менеджер видит сумму ремонта
    repairs = db_rows(app, "SELECT * FROM repairs")
    assert len(repairs) == 1
    row = dict(repairs[0])
    assert row["cost_kop"] == 320000
    assert row["finish_event_id"] is not None
    # оба события связаны с одним ремонтом, осмотром и контейнером
    start_ev = db_rows(app, "SELECT * FROM events WHERE id = ?",
                       (row["start_event_id"],))[0]
    finish_ev = db_rows(app, "SELECT * FROM events WHERE id = ?",
                        (row["finish_event_id"],))[0]
    assert start_ev["kind"] == "REPAIR_STARTED"
    assert finish_ev["kind"] == "REPAIR_FINISHED"
    assert start_ev["container_id"] == finish_ev["container_id"]
    insp = db_rows(app, "SELECT * FROM inspections WHERE id = ?",
                   (row["inspection_id"],))[0]
    assert insp["description"] == "вмятина двери"
    assert insp["event_id"] != row["start_event_id"]


def test_double_start_rejected(tmp_path):
    """Второй старт при открытом ремонте отклонён без дублей."""
    app, passwords, client, csrf = setup_damaged(tmp_path)
    start_ok(client, csrf)
    again = post_repair(
        client, csrf, "start", "t14-start2", "2026-12-05T10:30",
        contractor="Другой",
    )
    assert again.status_code == 200
    assert "ремонт уже открыт" in again.text
    assert len(db_rows(app, "SELECT * FROM repairs")) == 1
    assert len(db_rows(
        app, "SELECT * FROM events WHERE kind = 'REPAIR_STARTED'")) == 1


def test_repeat_finish_and_replay(tmp_path):
    """Повторное закрытие отклонено, replay тем же ключом не создаёт дубль."""
    app, passwords, client, csrf = setup_damaged(tmp_path)
    start_ok(client, csrf)
    first = post_repair(
        client, csrf, "finish", "t14-rep", "2026-12-05T11:00", cost="3200.00"
    )
    assert first.status_code == 303
    second = post_repair(
        client, csrf, "finish", "t14-rep2", "2026-12-05T11:10", cost="100.00"
    )
    assert second.status_code == 200
    assert "нет открытого ремонта" in second.text
    replay = post_repair(
        client, csrf, "finish", "t14-rep", "2026-12-05T11:00", cost="3200.00"
    )
    assert replay.status_code == 303
    assert len(db_rows(
        app, "SELECT * FROM events WHERE kind = 'REPAIR_FINISHED'")) == 1
    assert db_rows(app, "SELECT cost_kop FROM repairs")[0]["cost_kop"] == 320000


def test_negative_cost_rejected(tmp_path):
    """Отрицательная цена отклоняется, ремонт остаётся открытым."""
    app, passwords, client, csrf = setup_damaged(tmp_path)
    start_ok(client, csrf)
    bad = post_repair(
        client, csrf, "finish", "t14-neg", "2026-12-05T11:00", cost="-100"
    )
    assert bad.status_code == 200
    assert "отрицательн" in bad.text
    assert db_rows(
        app, "SELECT * FROM events WHERE kind = 'REPAIR_FINISHED'") == []
    assert db_rows(app, "SELECT finish_event_id FROM repairs")[0][0] is None


def test_finish_repair_same_key_other_cost_409(tmp_path):
    """Тот же ключ завершения с другой ценой: 409, событие одно, цена старая."""
    app, passwords, client, csrf = setup_damaged(tmp_path)
    start_ok(client, csrf)
    first = post_repair(
        client, csrf, "finish", "t14-conf", "2026-12-05T11:00", cost="3200.00"
    )
    assert first.status_code == 303
    conflict = post_repair(
        client, csrf, "finish", "t14-conf", "2026-12-05T11:00", cost="100.00"
    )
    assert conflict.status_code == 409
    assert len(db_rows(
        app, "SELECT * FROM events WHERE kind = 'REPAIR_FINISHED'")) == 1
    assert db_rows(app, "SELECT cost_kop FROM repairs")[0]["cost_kop"] == 320000


def test_second_repair_after_finish_rejected(tmp_path):
    """После завершения ремонта повторный старт по старому осмотру запрещён."""
    app, passwords, client, csrf = setup_damaged(tmp_path)
    start_ok(client, csrf)
    finish = post_repair(
        client, csrf, "finish", "t14-fin3", "2026-12-05T11:00", cost="3200.00"
    )
    assert finish.status_code == 303
    again = post_repair(
        client, csrf, "start", "t14-start3", "2026-12-05T11:30",
        contractor="ДемоСервис",
    )
    assert again.status_code == 200
    assert "не повреждён" in again.text
    assert len(db_rows(
        app, "SELECT * FROM events WHERE kind = 'REPAIR_STARTED'")) == 1


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_money_rejected(tmp_path, bad):
    """NaN и ±Infinity в ставке и стоимости отклоняются без событий."""
    app, passwords, terminal, csrf_t = setup_damaged(
        tmp_path, key=f"t14-nf-{bad}"
    )
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    rent = manager.post(
        f"/containers/{NUMBER}/rent",
        data={
            "action": "issue",
            "occurred_at": "2026-12-06T09:00",
            "csrf": csrf_m,
            "request_key": f"t14-nf-rate-{bad}",
            "tenant": "ООО «Демо»",
            "rate": bad,
            "free_days": "0",
        },
    )
    assert rent.status_code == 200
    assert "ставка" in rent.text
    start_ok(terminal, csrf_t, key=f"t14-nf-start-{bad}")
    fin = post_repair(
        terminal, csrf_t, "finish", f"t14-nf-fin-{bad}",
        "2026-12-05T11:00", cost=bad,
    )
    assert fin.status_code == 200
    assert "стоимость" in fin.text
    assert db_rows(
        app,
        "SELECT * FROM events WHERE kind = 'ISSUED'"
        " AND occurred_at > '2026-12-05T00:00:00Z'",
    ) == []
    assert db_rows(
        app, "SELECT * FROM events WHERE kind = 'REPAIR_FINISHED'") == []


def test_issue_forbidden_during_open_repair(tmp_path):
    """Выдача запрещена до завершения ремонта, после завершения разрешена."""
    app, passwords, client, csrf = setup_damaged(tmp_path)
    start_ok(client, csrf)
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    denied = manager.post(
        f"/containers/{NUMBER}/rent",
        data={
            "action": "issue",
            "occurred_at": "2026-12-05T10:40",
            "csrf": csrf_m,
            "request_key": "t14-try-issue",
            "tenant": "ООО «Демо»",
            "rate": "1500.00",
            "free_days": "0",
        },
    )
    assert denied.status_code == 200
    assert "выдача" in denied.text and "запрещена" in denied.text
    assert db_rows(
        app, "SELECT * FROM events WHERE kind = 'ISSUED' AND occurred_at > ?",
        ("2026-12-05T00:00:00Z",)) == []
    finish = post_repair(
        client, csrf, "finish", "t14-fin2", "2026-12-05T11:00", cost="3200.00"
    )
    assert finish.status_code == 303
    allowed = manager.post(
        f"/containers/{NUMBER}/rent",
        data={
            "action": "issue",
            "occurred_at": "2026-12-05T12:00",
            "csrf": csrf_m,
            "request_key": "t14-issue2",
            "tenant": "ООО «Демо»",
            "rate": "1500.00",
            "free_days": "0",
        },
        follow_redirects=False,
    )
    assert allowed.status_code == 303, allowed.text
