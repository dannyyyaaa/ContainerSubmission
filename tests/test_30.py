"""Аналитика дашборда, внимание и московская дата на синтетических данных."""
import re
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import billing, db, events, summary
from app.main import create_app, moscow_header_date, msk_to_utc
from tools.accounts import create_accounts

AS_OF = "2026-12-16T09:00:00Z"
AS_OF_PARAM = "2026-12-16T12:00"


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    app = create_app({
        "env": "test",
        "data_dir": tmp_path_factory.mktemp("dashboard") / "data",
    })
    passwords = create_accounts(app.state.config["db_path"])
    clients = {}
    for role in ("dispatcher", "terminal", "accountant"):
        client = TestClient(app)
        response = client.post(
            "/login", data={"login": role, "password": passwords[role]},
            follow_redirects=False,
        )
        assert response.status_code == 303
        clients[role] = client

    conn = db.connect(app.state.config["db_path"])
    actor = conn.execute(
        "SELECT id FROM users WHERE login = 'dispatcher'"
    ).fetchone()["id"]

    def add_container(number):
        return conn.execute(
            "INSERT INTO containers (number, type, created_at) VALUES (?, '40HC', ?)",
            (number, "2026-11-30T00:00:00Z"),
        ).lastrowid

    def add_event(container_id, kind, at, payload):
        return events.append(
            conn, container_id, kind, msk_to_utc(at), actor, payload,
            recorded_at=msk_to_utc(at),
        )

    with db.operation(conn):
        ids = {f"TEST{index:06d}": add_container(f"TEST{index:06d}")
               for index in range(1, 7)}
        add_event(ids["TEST000002"], "ARRIVED", "2026-12-10T09:00", {
            "location": "Терминал Север", "load": "empty", "condition": "damaged",
        })
        add_event(ids["TEST000002"], "LOAD_SET", "2026-12-15T09:00", {
            "load": "laden",
        })
        add_event(ids["TEST000003"], "ARRIVED", "2026-12-11T09:00", {
            "location": "Терминал Север", "load": "empty", "condition": "damaged",
        })
        add_event(ids["TEST000003"], "REPAIR_STARTED", "2026-12-11T10:00", {
            "contractor": "Синтетический сервис",
        })
        add_event(ids["TEST000004"], "ARRIVED", "2026-12-12T09:00", {
            "location": "Терминал Юг", "load": "empty", "condition": "ok",
        })
        add_event(ids["TEST000004"], "ISSUED", "2026-12-12T10:00", {
            "tenant": "Синтетический клиент", "rate_kop": 10000, "free_days": 0,
        })
        add_event(ids["TEST000005"], "ARRIVED", "2026-12-01T08:00", {
            "location": "Терминал Север", "load": "empty", "condition": "ok",
        })
        issued = add_event(ids["TEST000005"], "ISSUED", "2026-12-01T09:00", {
            "tenant": "Синтетический клиент", "rate_kop": 10000, "free_days": 0,
        })
        returned = add_event(ids["TEST000005"], "RETURNED", "2026-12-05T10:00", {
            "location": "Терминал Север", "load": "empty",
        })
        charge = billing.record_charge(conn, issued, returned)
        conn.execute(
            "INSERT INTO invoices (charge_id, key, number, status, last_error)"
            " VALUES (?, 'synthetic-error', 'DEMO-ERR-1', 'error', ?)",
            (charge["id"], "Синтетическая ошибка отправки"),
        )
        add_event(ids["TEST000006"], "ARRIVED", "2026-12-14T09:00", {
            "location": "Терминал Юг", "load": "empty", "condition": "ok",
        })
        add_event(ids["TEST000006"], "LOAD_SET", "2026-12-16T08:00", {
            "load": "laden",
        })
        add_event(ids["TEST000006"], "LOAD_SET", "2026-12-17T08:00", {
            "load": "empty",
        })
    conn.close()
    return app, clients


def test_fleet_ring_reconciles_to_known_containers():
    statuses = ["in_use", "in_use", "idle", "repair", "damaged",
                "unknown", "unknown"]
    rows = [{"id": index, "number": f"T{index}"} for index in range(7)]
    states = {}
    for index, status in enumerate(statuses):
        state = events.State()
        if status == "in_use":
            state.trip = "T"
        elif status == "idle":
            state.location = "Терминал"
        elif status == "repair":
            state.damaged = state.repair_open = True
        elif status == "damaged":
            state.damaged = True
        states[index] = state
    chart = summary.fleet_status_chart(rows, states)
    assert sum(item["count"] for item in chart["segments"]) == chart["known"] == 5
    assert sum(item["units"] for item in chart["segments"]) == 1000
    assert chart["unknown"] == 2
    assert chart["in_use_percent"] == 40
    assert {item["color"] for item in chart["segments"]} == {
        "#1f7a50", "#3d5fbf", "#d49a1f", "#b8382f",
    }


def test_terminals_are_sorted_and_grouped_after_six():
    counts = [5, 4, 3, 2, 1, 1, 1, 1]
    rows = []
    states = {}
    for terminal, count in enumerate(counts):
        for _ in range(count):
            container_id = len(rows)
            rows.append({"id": container_id})
            states[container_id] = events.State(location=f"Т{terminal + 1}")
    bars = summary.terminal_bars(rows, states)
    assert [bar["count"] for bar in bars] == [5, 4, 3, 2, 1, 1, 2]
    assert [bar["name"] for bar in bars] == ["Т1", "Т2", "Т3", "Т4", "Т5", "Т6", "Прочие"]
    assert bars[-1]["color"] == "#6b7280"


def test_fourteen_days_have_no_gaps_and_respect_slice(scenario):
    app, clients = scenario
    conn = db.connect(app.state.config["db_path"])
    try:
        chart = summary.events_14_days(conn, AS_OF)
        recent = summary.recent_events(conn, AS_OF)
    finally:
        conn.close()
    assert len(chart["points"]) == 14
    assert [point["date"] for point in chart["points"]] == [
        (date(2026, 12, 3) + timedelta(days=index)).isoformat()
        for index in range(14)
    ]
    assert chart["points"][1]["count"] == 0
    assert chart["points"][2]["count"] == 1
    assert chart["total"] == 9
    assert len(recent) == 10
    assert recent[0]["at_msk"] == "16.12.2026 08:00"
    assert recent[0]["kind_ru"] == "Изменение загрузки"
    assert recent[0]["actor"] == "dispatcher"
    html = clients["dispatcher"].get("/", params={"as_of": AS_OF_PARAM}).text
    days = re.findall(r'data-event-day="(\d{4}-\d{2}-\d{2})"', html)
    assert len(days) == 14
    assert html.count('class="event-bar"') == 14
    assert html.count("<li>\n        <span class=\"recent-kind\"") == 10


def test_attention_matches_cards_and_bell(scenario):
    _app, clients = scenario
    expected = {
        "damaged": ("TEST000002", "st-damaged"),
        "repair": ("TEST000003", "st-repair"),
        "rent": ("TEST000004", "st-in_use"),
        "idle": ("TEST000005", "st-idle"),
    }
    html = clients["dispatcher"].get("/", params={"as_of": AS_OF_PARAM}).text
    assert 'class="notification-count" aria-hidden="true">4</span>' in html
    assert html.count("data-attention-kind=") == 4
    for kind, (number, chip) in expected.items():
        assert f'data-attention-kind="{kind}"' in html
        assert f'href="/containers/{number}?as_of={AS_OF_PARAM.replace(":", "%3A")}"' in html
        card = clients["dispatcher"].get(
            f"/containers/{number}", params={"as_of": AS_OF_PARAM}
        ).text
        assert f'class="status-truck status-truck-lg {chip}"' in card
    accountant = clients["accountant"].get("/", params={"as_of": AS_OF_PARAM}).text
    assert 'class="notification-count" aria-hidden="true">5</span>' in accountant
    assert 'data-attention-kind="invoice"' in accountant
    assert "Счёт с ошибкой отправки" in accountant
    assert "Синтетическая ошибка отправки" not in accountant
    card = clients["accountant"].get(
        "/containers/TEST000005", params={"as_of": AS_OF_PARAM}
    ).text
    assert "Синтетическая ошибка отправки" in card


def test_dispatcher_and_terminal_have_no_new_financial_data(scenario):
    _app, clients = scenario
    for role in ("dispatcher", "terminal"):
        html = clients[role].get("/", params={"as_of": AS_OF_PARAM}).text
        assert 'data-attention-kind="invoice"' not in html
        assert "Счёт с ошибкой отправки" not in html
        assert "DEMO-ERR-1" not in html
        assert "100,00" not in html and "10000" not in html
        assert 'data-finance="' not in html


def test_header_uses_current_moscow_date(scenario, monkeypatch):
    _app, clients = scenario
    monkeypatch.setattr(
        "app.main.events.utc_now", lambda: "2026-12-15T21:30:00Z"
    )
    expected = moscow_header_date("2026-12-15T21:30:00Z")
    assert expected == {"iso": "2026-12-16", "label": "среда, 16 декабря"}
    for path in ("/", "/summary"):
        html = clients["dispatcher"].get(path).text
        assert '<time datetime="2026-12-16">среда, 16 декабря</time>' in html
        assert ">16.12.2026</time>" not in html


def test_empty_slice_has_clear_states(scenario):
    _app, clients = scenario
    html = clients["dispatcher"].get(
        "/", params={"as_of": "2025-12-16T12:00"}
    ).text
    assert "Нет контейнеров с известным состоянием." in html
    assert "Нет данных о размещении контейнеров по терминалам." in html
    assert "Событий за последние 14 дней нет." in html
    assert "Контейнеров, требующих внимания, нет." in html
    assert "Событий в выбранном срезе пока нет." in html
    assert '<script src="/static/app.js" defer></script>' in html
    assert html.count("<script") == 1 and "<animate" not in html
