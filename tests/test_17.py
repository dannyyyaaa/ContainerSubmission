"""Задача 17: GET /summary — группы состояний, период затрат, расшифровка."""
import datetime
import io
import re
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import auth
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


def setup_park(tmp_path, key="t17", stage="assigned"):
    """Парк из 8 контейнеров; NUMBER проходит эталонную хронологию до stage."""
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    dispatcher = TestClient(app)
    csrf_d = login(dispatcher, "dispatcher", passwords["dispatcher"])
    # регистрация парка раньше срезов сводки: created_at <= as_of
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            auth, "utcnow",
            lambda: datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc),
        )
        data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
        html = dispatcher.post(
            "/imports/preview",
            data={"csrf": csrf_d},
            files={"file": ("demo.xlsx", data, "application/octet-stream")},
        ).text
        import_id = int(re.search(r"импорта №(\d+)", html).group(1))
        dispatcher.post(f"/imports/{import_id}/confirm", data={"csrf": csrf_d})
    for kind, at, extra in (
        ("ARRIVED", "2026-12-01T08:00",
         {"location": "Терминал Север", "load": "empty", "condition": "ok"}),
        ("ASSIGNED", "2026-12-01T08:10", {"trip": "TR-204"}),
    ):
        payload = {
            "kind": kind,
            "occurred_at": at,
            "csrf": csrf_d,
            "request_key": f"{key}-{kind.lower()}",
        }
        payload.update(extra)
        response = dispatcher.post(
            f"/containers/{NUMBER}/events", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    if stage == "assigned":
        return app, passwords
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
    terminal = TestClient(app)
    csrf_t = login(terminal, "terminal", passwords["terminal"])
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
    response = terminal.post(
        f"/containers/{NUMBER}/repair",
        data={
            "action": "start",
            "occurred_at": "2026-12-05T10:20",
            "csrf": csrf_t,
            "request_key": f"{key}-rstart",
            "contractor": "ДемоСервис",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    if stage == "repair_open":
        return app, passwords
    response = terminal.post(
        f"/containers/{NUMBER}/repair",
        data={
            "action": "finish",
            "occurred_at": "2026-12-05T11:00",
            "csrf": csrf_t,
            "request_key": f"{key}-rfin",
            "cost": "3200.00",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return app, passwords


def get_summary(client, **params):
    response = client.get("/summary", params=params)
    assert response.status_code == 200, response.text
    return response.text


def group_count(html, key):
    match = re.search(
        rf'data-group="{key}".*?<td class="count">(\d+)</td>', html, re.DOTALL
    )
    assert match, f"группа {key} не найдена"
    return int(match.group(1))


def costs_total(html):
    match = re.search(r'class="costs-total">Итого затраты на ремонт: ([\d ]+,\d{2}) руб\.', html)
    assert match, "итог затрат не найден"
    return match.group(1)


def test_initial_slice_8_7_1(tmp_path):
    """Чистый demo: 8 всего, 7 без данных, 1 в работе после назначения рейса."""
    app, passwords = setup_park(tmp_path, key="t17-a", stage="assigned")
    client = TestClient(app)
    login(client, "manager", passwords["manager"])
    html = get_summary(client, as_of="2026-12-02T00:00")
    assert "Всего контейнеров: 8. Сумма групп: 8." in html
    assert group_count(html, "unknown") == 7
    assert group_count(html, "in_use") == 1
    assert group_count(html, "repair") == 0
    assert group_count(html, "idle") == 0
    assert re.search(r'data-group="in_use".*?' + NUMBER, html, re.DOTALL)
    assert "Сумма групп равна парку" in html
    assert costs_total(html) == "0,00"


def test_repair_open_has_no_costs(tmp_path):
    """Во время открытого ремонта: группа «в ремонте» 1, затрат нет."""
    app, passwords = setup_park(tmp_path, key="t17-b", stage="repair_open")
    client = TestClient(app)
    login(client, "manager", passwords["manager"])
    html = get_summary(client, as_of="2026-12-05T10:30")
    assert group_count(html, "repair") == 1
    assert group_count(html, "in_use") == 0
    assert group_count(html, "unknown") == 7
    assert costs_total(html) == "0,00"
    assert "Завершённых ремонтов в периоде нет" in html


def test_finished_idle_and_3200_once(tmp_path):
    """После ремонта: 1 в простое, 3200 руб. один раз с расшифровкой до события."""
    app, passwords = setup_park(tmp_path, key="t17-c", stage="finished")
    client = TestClient(app)
    login(client, "accountant", passwords["accountant"])
    html = get_summary(client, as_of="2026-12-06T00:00")
    assert group_count(html, "idle") == 1
    assert group_count(html, "repair") == 0
    assert "Всего контейнеров: 8. Сумма групп: 8." in html
    assert costs_total(html) == "3 200,00"
    rows = re.findall(r'class="cost-row"', html)
    assert len(rows) == 1
    assert re.search(
        r'class="cost-row".*?' + NUMBER + r'.*?событие №\d+.*?05\.12\.2026 11:00'
        r'.*?3 200,00',
        html,
        re.DOTALL,
    )


def test_period_bounds_inclusive_end(tmp_path):
    """Обе календарные даты включительны; внутри кода конец — следующий день."""
    app, passwords = setup_park(tmp_path, key="t17-d", stage="finished")
    client = TestClient(app)
    login(client, "accountant", passwords["accountant"])
    at = "2026-12-10T00:00"
    before = get_summary(
        client, as_of=at, period_from="2026-12-01", period_to="2026-12-04"
    )
    assert costs_total(before) == "0,00"
    after = get_summary(
        client, as_of=at, period_from="2026-12-06", period_to="2026-12-31"
    )
    assert costs_total(after) == "0,00"
    inside = get_summary(
        client, as_of=at, period_from="2026-12-05", period_to="2026-12-05"
    )
    assert costs_total(inside) == "3 200,00"
    wide = get_summary(
        client, as_of=at, period_from="2026-12-01", period_to="2026-12-31"
    )
    assert costs_total(wide) == "3 200,00"
    assert len(re.findall(r'class="cost-row"', wide)) == 1


def test_projection_matches_board(tmp_path):
    """Статус NUMBER на доске совпадает с группой сводки в обоих срезах."""
    app, passwords = setup_park(tmp_path, key="t17-e", stage="finished")
    client = TestClient(app)
    login(client, "dispatcher", passwords["dispatcher"])
    board = client.get("/", params={"q": NUMBER}).text
    assert re.search(NUMBER + r"[\s\S]*?простой", board)
    html = get_summary(client, as_of="2026-12-06T00:00")
    assert group_count(html, "idle") == 1
    assert group_count(html, "repair") == 0
    early = get_summary(client, as_of="2026-12-01T08:30")
    assert re.search(r'data-group="in_use".*?' + NUMBER, early, re.DOTALL)


def test_slice_before_registration_empty(tmp_path):
    """Срез до регистрации парка: карточки с created_at > as_of не входят."""
    app, passwords = setup_park(tmp_path, key="t17-g", stage="assigned")
    client = TestClient(app)
    login(client, "dispatcher", passwords["dispatcher"])
    html = get_summary(client, as_of="2026-11-29T00:00")
    assert "Всего контейнеров: 0. Сумма групп: 0." in html


def test_access_rules(tmp_path):
    """Аноним уходит на вход; все четыре роли видят сводку."""
    app, passwords = setup_park(tmp_path, key="t17-f", stage="assigned")
    anon = TestClient(app)
    response = anon.get("/summary", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"
    for role in ("dispatcher", "manager", "terminal", "accountant"):
        client = TestClient(app)
        login(client, role, passwords[role])
        assert client.get("/summary").status_code == 200
