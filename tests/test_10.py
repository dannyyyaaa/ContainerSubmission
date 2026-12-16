"""Задача 10: карточка контейнера, события диспетчера, фильтры доски."""
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import db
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
        "reason": "проверка",
    }
    data.update(fields)
    return client.post(
        f"/containers/{NUMBER}/events", data=data, follow_redirects=False
    )


def setup_with_events(tmp_path):
    app, passwords, client = make_client(tmp_path)
    csrf = login(client, "dispatcher", passwords["dispatcher"])
    import_demo(client, csrf)
    r1 = post_event(
        client, "ARRIVED", "2026-12-01T08:00", csrf,
        location="Терминал Север", load="empty", condition="ok",
    )
    r2 = post_event(client, "ASSIGNED", "2026-12-01T08:10", csrf, trip="TR-204")
    r3 = post_event(client, "LOAD_SET", "2026-12-01T08:20", csrf, load="laden")
    r4 = post_event(client, "UNASSIGNED", "2026-12-01T08:30", csrf)
    return app, passwords, client, csrf, (r1, r2, r3, r4)


def test_four_dispatcher_events_accepted(tmp_path):
    _app, _pw, client, _csrf, responses = setup_with_events(tmp_path)
    kinds = ("ARRIVED", "ASSIGNED", "LOAD_SET", "UNASSIGNED")
    for response, kind in zip(responses, kinds):
        assert response.status_code == 303
        assert f"ok={kind}" in response.headers["location"]
        card = client.get(response.headers["location"]).text
        assert "Событие записано:" in card


def test_card_shows_trip_and_history(tmp_path):
    _app, _pw, client, _csrf, _r = setup_with_events(tmp_path)
    card = client.get(f"/containers/{NUMBER}").text
    assert "TR-204" in card  # рейс из истории
    assert "Терминал Север" in card
    assert card.count('class="history-row"') == 4
    assert "dispatcher" in card  # автор
    assert "проверка" in card  # причина
    assert "До" in card and "После" in card  # колонки до/после
    assert "01.12.2026 08:10" in card  # время по Москве
    assert 'href="/"' in card  # ссылка на доску


def test_board_shows_trip_and_filters(tmp_path):
    _app, _pw, client, _csrf, _r = setup_with_events(tmp_path)
    board = client.get("/").text
    assert NUMBER in board
    assert "Терминал Север" in board
    assert "гружёный" in board
    assert 'href="/containers/' in board

    # фильтр по терминалу
    hit = client.get("/", params={"location": "Север"}).text
    assert NUMBER in hit
    miss = client.get("/", params={"location": "Юг"}).text
    assert f'number-link" href="/containers/{NUMBER}' not in miss

    # фильтр по статусу: после UNASSIGNED контейнер в простое
    assert NUMBER in client.get("/", params={"status": "idle"}).text
    assert f'number-link" href="/containers/{NUMBER}' not in client.get("/", params={"status": "in_use"}).text

    # фильтр по загрузке: LOAD_SET laden
    assert NUMBER in client.get("/", params={"load": "laden"}).text
    assert f'number-link" href="/containers/{NUMBER}' not in client.get("/", params={"load": "empty"}).text

    # фильтр по наличию рейса: назначение снято
    assert NUMBER in client.get("/", params={"trip": "no"}).text
    assert f'number-link" href="/containers/{NUMBER}' not in client.get("/", params={"trip": "yes"}).text

    # рейс виден в фильтре «есть рейс» сразу после ASSIGNED — проверим на
    # другом клиенте до снятия назначения
    app2, pw2, client2 = make_client(tmp_path / "second")
    csrf2 = login(client2, "dispatcher", pw2["dispatcher"])
    import_demo(client2, csrf2)
    post_event(
        client2, "ARRIVED", "2026-12-01T08:00", csrf2,
        location="Терминал Север", load="empty", condition="ok",
    )
    post_event(client2, "ASSIGNED", "2026-12-01T08:10", csrf2, trip="TR-204")
    assert NUMBER in client2.get("/", params={"trip": "yes"}).text
    assert NUMBER in client2.get("/", params={"status": "in_use"}).text
    assert "TR-204" in client2.get(f"/containers/{NUMBER}").text


def test_fake_issued_rejected(tmp_path):
    _app, _pw, client, csrf, _r = setup_with_events(tmp_path)
    response = client.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ISSUED",
            "occurred_at": "2026-12-01T09:00",
            "csrf": csrf,
            "request_key": "fake-issued",
            "tenant": "Злоумышленник",
            "rate_kop": "1",
            "free_days": "0",
        },
    )
    assert response.status_code == 400
    assert "ARRIVED" in response.text
    conn = sqlite3.connect(str(_app.state.config["db_path"]))
    count = conn.execute(
        "SELECT COUNT(*) FROM events WHERE kind = 'ISSUED'"
    ).fetchone()[0]
    conn.close()
    assert count == 0


def test_card_unknown_container_404(tmp_path):
    _app, passwords, client = make_client(tmp_path)
    login(client, "dispatcher", passwords["dispatcher"])
    assert client.get("/containers/CSQU3054383").status_code == 404


def test_manager_reads_card_without_forms(tmp_path):
    _app, passwords, client, _csrf, _r = setup_with_events(tmp_path)
    manager = TestClient(client.app)
    manager.post(
        "/login",
        data={"login": "manager", "password": passwords["manager"]},
        follow_redirects=False,
    )
    card = manager.get(f"/containers/{NUMBER}").text
    assert "TR-204" in card
    assert "Новое событие" not in card
    denied = manager.post(
        f"/containers/{NUMBER}/events", data={"kind": "ARRIVED"}
    )
    assert denied.status_code == 403


def test_board_single_batch_query(tmp_path, monkeypatch):
    """Число запросов к БД на доске не зависит от числа контейнеров."""

    class CountingConn:
        def __init__(self, conn, counter):
            self._conn = conn
            self._counter = counter

        def execute(self, *args, **kwargs):
            self._counter["n"] += 1
            return self._conn.execute(*args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    def counted_client(subdir, with_events):
        app, passwords, client = make_client(tmp_path / subdir)
        csrf = login(client, "dispatcher", passwords["dispatcher"])
        import_demo(client, csrf)
        if not with_events:
            # оставляем один контейнер, чтобы сравнить 1 против 8
            conn = sqlite3.connect(str(app.state.config["db_path"]))
            conn.execute("DELETE FROM containers WHERE number != ?", (NUMBER,))
            conn.commit()
            conn.close()
        else:
            post_event(
                client, "ARRIVED", "2026-12-01T08:00", csrf,
                location="Терминал Север", load="empty", condition="ok",
            )
        counter = {"n": 0}
        real_connect = db.connect
        monkeypatch.setattr(
            db,
            "connect",
            lambda path: CountingConn(real_connect(path), counter),
        )
        client.get("/")
        monkeypatch.setattr(db, "connect", real_connect)
        return counter["n"]

    one = counted_client("one", with_events=False)
    eight = counted_client("eight", with_events=True)
    assert one == eight
