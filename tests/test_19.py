"""Задача 19: сквозной прогон пяти шагов через TestClient + tools.eval."""
import datetime
import io
import re
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import auth
from app.main import create_app
from tools import eval as eval_tool
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    import subprocess
    import sys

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


def db_counts(app):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    counts = {
        t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        for t in ("containers", "import_rows", "charges", "invoices",
                  "mock_receipts", "events")
    }
    row_results = conn.execute(
        "SELECT result, COUNT(*) FROM import_rows GROUP BY result"
    ).fetchall()
    charge = conn.execute(
        "SELECT total_days, free_used, paid_days, amount_kop FROM charges"
    ).fetchone()
    invoice = conn.execute("SELECT number, status FROM invoices").fetchone()
    repair = conn.execute("SELECT cost_kop FROM repairs").fetchone()
    conn.close()
    return counts, dict(row_results), charge, invoice, repair


def five_steps(data_dir, key="t19"):
    """Все пять шагов демо через формы, CSRF и роли, без записи в БД."""
    app = create_app({"env": "test", "data_dir": data_dir})
    passwords = create_accounts(app.state.config["db_path"])

    # Шаг 1: диспетчер импортирует реестр
    dispatcher = TestClient(app)
    csrf_d = login(dispatcher, "dispatcher", passwords["dispatcher"])
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    # регистрация парка раньше срезов сводки: created_at <= as_of
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            auth, "utcnow",
            lambda: datetime.datetime(2026, 11, 30, tzinfo=datetime.timezone.utc),
        )
        response = dispatcher.post(
            "/imports/preview",
            data={"csrf": csrf_d},
            files={"file": ("demo.xlsx", data, "application/octet-stream")},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        import_id = int(response.headers["location"].rsplit("/", 1)[1])
        html = dispatcher.get(f"/imports/{import_id}").text
        assert "CHECK_DIGIT" in html and "DUPLICATE" in html
        first = dispatcher.post(
            f"/imports/{import_id}/confirm", data={"csrf": csrf_d},
            follow_redirects=False,
        )
        assert first.status_code == 303
        assert "created=8" in first.headers["location"]
        repeat = dispatcher.post(
            f"/imports/{import_id}/confirm", data={"csrf": csrf_d},
            follow_redirects=False,
        )
        assert "created=0" in repeat.headers["location"]

    # Шаг 2: поиск, прибытие, рейс TR-204
    board = dispatcher.get("/", params={"q": NUMBER}).text
    assert NUMBER in board
    for kind, at, extra in (
        ("ARRIVED", "2026-12-01T08:00",
         {"location": "Терминал Север", "load": "empty", "condition": "ok"}),
        ("ASSIGNED", "2026-12-01T08:10", {"trip": "TR-204"}),
    ):
        payload = {
            "kind": kind, "occurred_at": at, "csrf": csrf_d,
            "request_key": f"{key}-{kind.lower()}",
        }
        payload.update(extra)
        response = dispatcher.post(
            f"/containers/{NUMBER}/events", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    assert "TR-204" in dispatcher.get("/", params={"q": NUMBER}).text

    # Шаг 3: менеджер выдаёт и возвращает; начисление фиксируется
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    for action, at, extra in (
        ("issue", "2026-12-01T09:00",
         {"tenant": "ООО «Демо»", "rate": "1500.00", "free_days": "2"}),
        ("return", "2026-12-05T10:00",
         {"location": "Терминал Север", "load": "empty"}),
    ):
        payload = {
            "action": action, "occurred_at": at, "csrf": csrf_m,
            "request_key": f"{key}-{action}",
        }
        payload.update(extra)
        response = manager.post(
            f"/containers/{NUMBER}/rent", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    card = manager.get(f"/containers/{NUMBER}").text
    assert "4 500,00" in card

    # Шаг 3 (продолжение): терминал осматривает, открывает и завершает ремонт
    terminal = TestClient(app)
    csrf_t = login(terminal, "terminal", passwords["terminal"])
    response = terminal.post(
        f"/containers/{NUMBER}/inspection",
        data={
            "csrf": csrf_t, "request_key": f"{key}-insp",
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
            "action": action, "occurred_at": at, "csrf": csrf_t,
            "request_key": f"{key}-{action}",
        }
        payload.update(extra)
        response = terminal.post(
            f"/containers/{NUMBER}/repair", data=payload, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    card = terminal.get(f"/containers/{NUMBER}").text
    assert "3 200,00" not in card  # терминал не видит финансовые детали ремонта
    card_m = manager.get(f"/containers/{NUMBER}").text
    assert "3 200,00" in card_m

    # Шаг 4: бухгалтер отправляет счёт и обновляет статус, счёт один
    accountant = TestClient(app)
    csrf_a = login(accountant, "accountant", passwords["accountant"])
    card = accountant.get(f"/containers/{NUMBER}").text
    charge_id = int(re.search(r"/charges/(\d+)/send", card).group(1))
    for action in ("send", "refresh"):
        response = accountant.post(
            f"/charges/{charge_id}/{action}", data={"csrf": csrf_a},
            follow_redirects=False,
        )
        assert response.status_code == 303, response.text
        assert "error=" not in response.headers["location"]
    assert "DEMO-0001" in accountant.get(f"/containers/{NUMBER}").text

    # Шаг 5: сводка 8/7/1 в начальном срезе, простой и 3200 после ремонта
    early = dispatcher.get("/summary", params={"as_of": "2026-12-02T00:00"}).text
    assert "Всего контейнеров: 8. Сумма групп: 8." in early
    assert re.search(
        r'data-group="unknown".*?<td class="count">7</td>', early, re.DOTALL
    )
    assert re.search(
        r'data-group="in_use".*?<td class="count">1</td>', early, re.DOTALL
    )
    late = dispatcher.get("/summary", params={"as_of": "2026-12-06T00:00"}).text
    assert re.search(
        r'data-group="idle".*?<td class="count">1</td>', late, re.DOTALL
    )
    assert "3 200,00" not in late  # диспетчер не видит финансовые детали
    late_m = manager.get("/summary", params={"as_of": "2026-12-06T00:00"}).text
    assert "Итого затраты на ремонт: 3 200,00 руб." in late_m
    return app, passwords


def test_five_steps_end_to_end(tmp_path):
    """Пять шагов только через маршруты; контрольные значения из БД читаем."""
    app, _passwords = five_steps(tmp_path / "data")
    counts, results, charge, invoice, repair = db_counts(app)
    assert counts["containers"] == 8
    assert results == {"OK": 8, "CHECK_DIGIT": 1, "DUPLICATE": 1}
    assert charge == (5, 2, 3, 450000)
    assert repair == (320000,)
    assert invoice == ("DEMO-0001", "issued")
    assert counts["invoices"] == 1
    assert counts["mock_receipts"] == 1


def test_restart_keeps_result(tmp_path):
    """Перезапуск приложения: данные на месте, второй счёт не создаётся."""
    data_dir = tmp_path / "data"
    app, passwords = five_steps(data_dir, key="t19-restart")
    restarted = create_app({"env": "test", "data_dir": data_dir})
    client = TestClient(restarted)
    csrf = login(client, "accountant", passwords["accountant"])
    card = client.get(f"/containers/{NUMBER}").text
    assert "DEMO-0001" in card
    charge_id = int(re.search(r"/charges/(\d+)/send", card).group(1))
    response = client.post(
        f"/charges/{charge_id}/send", data={"csrf": csrf},
        follow_redirects=False,
    )
    assert response.status_code == 303
    counts, _r, charge, invoice, repair = db_counts(restarted)
    assert counts["containers"] == 8
    assert counts["invoices"] == 1
    assert counts["mock_receipts"] == 1
    assert invoice == ("DEMO-0001", "issued")
    assert charge[3] == 450000
    assert repair == (320000,)
    summary = client.get("/summary", params={"as_of": "2026-12-06T00:00"}).text
    assert "Всего контейнеров: 8." in summary


def test_eval_demo_set(tmp_path):
    """tools.eval: система совпадает с эталоном, regex даёт 2 тихие ошибки."""
    rep = eval_tool.evaluate("demo", tmp_path / "eval-demo")
    assert rep["size"] == 10
    assert rep["system"]["correct"] == 10
    assert rep["system"]["accuracy"] == 1.0
    assert rep["system"]["silent"] == 0
    assert rep["system"]["explicit"] == 0
    assert rep["baseline"]["silent"] == 2
    assert rep["baseline"]["explicit"] == 0
    assert rep["baseline"]["accuracy"] == pytest.approx(0.8)
    rows = {d[0] for d in rep["baseline"]["details"]}
    assert rows == {10, 11}
    assert rep["system_time"] > 0
    assert rep["baseline_time"] > 0


def test_eval_large_set_separately(tmp_path):
    """Набор из 1000 уникальных номеров — отдельный прогон и замер времени."""
    rep = eval_tool.evaluate("large", tmp_path / "eval-large")
    assert rep["size"] == 1000
    assert rep["system"]["total"] == 1000
    assert rep["system"]["correct"] == 1000
    assert rep["system"]["accuracy"] == 1.0
    assert rep["system"]["silent"] == 0
    assert rep["system"]["explicit"] == 0
    assert rep["baseline"]["accuracy"] == 1.0
    assert rep["system_time"] > 0
