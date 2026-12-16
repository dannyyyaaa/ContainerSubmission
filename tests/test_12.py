"""Задача 12: начисление v1 по паре ISSUED/RETURNED, charge в транзакции возврата."""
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


def setup_rent(tmp_path, key="t12", issue_at="2026-12-01T09:00", **issue_overrides):
    """Чистый парк, прибытие и выдача менеджером; клиент готов к возврату."""
    app, passwords, client = make_client(tmp_path)
    csrf_d = login(client, "dispatcher", passwords["dispatcher"])
    import_demo(client, csrf_d)
    client.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED",
            "occurred_at": "2026-11-28T08:00",
            "csrf": csrf_d,
            "request_key": f"{key}-arrived",
            "location": "Терминал Север",
            "load": "empty",
            "condition": "ok",
        },
    )
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    fields = {
        "tenant": "ООО «Демо»",
        "rate": "1500.00",
        "free_days": "2",
    }
    fields.update(issue_overrides)
    response = post_rent(manager, "issue", issue_at, csrf_m, f"{key}-issue", **fields)
    assert response.status_code == 303, response.text
    return app, manager, csrf_m


def do_return(client, csrf, key="t12-return", at="2026-12-05T10:00"):
    return post_rent(
        client, "return", at, csrf, key,
        location="Терминал Север", load="empty",
    )


def read_charges(app):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT * FROM charges").fetchall()
    conn.close()
    return rows


def count_events(app, kind):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    count = conn.execute(
        "SELECT COUNT(*) FROM events WHERE kind = ?", (kind,)
    ).fetchone()[0]
    conn.close()
    return count


def test_charge_450000_and_breakdown(tmp_path):
    """Эталон: 5 дней, 2 льготных, 3 платных по 150000 коп. = 450000 коп."""
    app, client, csrf = setup_rent(tmp_path)
    response = do_return(client, csrf)
    assert response.status_code == 303
    charges = read_charges(app)
    assert len(charges) == 1
    charge = dict(charges[0])
    assert charge["total_days"] == 5
    assert charge["free_used"] == 2
    assert charge["paid_days"] == 3
    assert charge["rate_kop"] == 150000
    assert charge["amount_kop"] == 450000
    assert charge["rule_version"] == "v1"
    # ссылки на оба события
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    pair = {
        row[0]: row[1]
        for row in conn.execute(
            "SELECT kind, id FROM events WHERE kind IN ('ISSUED', 'RETURNED')"
        )
    }
    conn.close()
    assert charge["issue_event_id"] == pair["ISSUED"]
    assert charge["return_event_id"] == pair["RETURNED"]
    card = client.get(response.headers["location"]).text
    assert "Начисления" in card
    assert "4 500,00 руб." in card
    assert "5 дн., льготных 2, платных 3" in card
    assert f'href="#event-{pair["ISSUED"]}"' in card
    assert f'href="#event-{pair["RETURNED"]}"' in card
    assert f'id="event-{pair["ISSUED"]}"' in card
    assert f'id="event-{pair["RETURNED"]}"' in card


def test_one_day_rent(tmp_path):
    """Выдача и возврат в один московский день: 1 день."""
    app, client, csrf = setup_rent(tmp_path, key="one", free_days="0")
    response = do_return(client, csrf, key="one-return", at="2026-12-01T18:00")
    assert response.status_code == 303
    charge = dict(read_charges(app)[0])
    assert charge["total_days"] == 1
    assert charge["free_used"] == 0
    assert charge["paid_days"] == 1
    assert charge["amount_kop"] == 150000


def test_fully_free_rent(tmp_path):
    """Льгота покрывает все дни: сумма 0."""
    app, client, csrf = setup_rent(tmp_path, key="free", free_days="30")
    response = do_return(client, csrf, key="free-return")
    assert response.status_code == 303
    charge = dict(read_charges(app)[0])
    assert charge["total_days"] == 5
    assert charge["free_used"] == 5
    assert charge["paid_days"] == 0
    assert charge["amount_kop"] == 0


def test_month_boundary(tmp_path):
    """Выдача 30.11, возврат 02.12: 3 дня через границу месяца."""
    app, client, csrf = setup_rent(
        tmp_path, key="month", issue_at="2026-11-30T09:00", free_days="0"
    )
    response = do_return(client, csrf, key="month-return", at="2026-12-02T10:00")
    assert response.status_code == 303
    charge = dict(read_charges(app)[0])
    assert charge["total_days"] == 3
    assert charge["amount_kop"] == 450000


def test_rate_one_kop(tmp_path):
    """Ставка 0,01 руб. = 1 копейка, без float."""
    app, client, csrf = setup_rent(tmp_path, key="kop", rate="0.01", free_days="0")
    response = do_return(client, csrf, key="kop-return", at="2026-12-01T18:00")
    assert response.status_code == 303
    charge = dict(read_charges(app)[0])
    assert charge["rate_kop"] == 1
    assert charge["amount_kop"] == 1


def test_extra_decimals_rejected(tmp_path):
    """Три знака после запятой отклоняются, события нет."""
    app, passwords, client = make_client(tmp_path)
    csrf_d = login(client, "dispatcher", passwords["dispatcher"])
    import_demo(client, csrf_d)
    client.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED",
            "occurred_at": "2026-11-28T08:00",
            "csrf": csrf_d,
            "request_key": "dec-arrived",
            "location": "Терминал Север",
            "load": "empty",
            "condition": "ok",
        },
    )
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    response = post_rent(
        manager, "issue", "2026-12-01T09:00", csrf_m, "dec-issue",
        tenant="ООО «Демо»", rate="1500.001", free_days="2",
    )
    assert response.status_code == 200
    assert "не больше двух знаков" in response.text
    assert count_events(app, "ISSUED") == 0
    assert read_charges(app) == []


def test_return_replay_single_charge(tmp_path):
    """Повтор формы возврата с тем же ключом: одно событие и одно начисление."""
    app, client, csrf = setup_rent(tmp_path)
    first = do_return(client, csrf)
    assert first.status_code == 303
    second = do_return(client, csrf)
    assert second.status_code == 303
    assert count_events(app, "RETURNED") == 1
    assert len(read_charges(app)) == 1


def test_return_rolled_back_on_charge_error(tmp_path, monkeypatch):
    """Ошибка записи charge откатывает и событие RETURNED."""
    import app.billing as billing

    def boom(conn, issue, returned):
        raise billing.ChargeError("сбой фиксации начисления")

    monkeypatch.setattr("app.main.billing.record_charge", boom)
    app, client, csrf = setup_rent(tmp_path)
    response = do_return(client, csrf)
    assert response.status_code == 200
    assert "сбой фиксации начисления" in response.text
    assert count_events(app, "RETURNED") == 0
    assert read_charges(app) == []
