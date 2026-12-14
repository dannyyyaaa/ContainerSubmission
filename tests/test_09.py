import threading

import pytest
from fastapi.testclient import TestClient

from app import db, events
from app.main import create_app
from tools.accounts import create_accounts


@pytest.fixture()
def db_path(tmp_path):
    path = tmp_path / "data" / "demo.db"
    db.init_db(path)
    with db.connect(path) as conn:
        conn.execute(
            "INSERT INTO users (login, password_hash, role) VALUES ('u', 'h', 'dispatcher')"
        )
        conn.execute(
            "INSERT INTO containers (number, type, created_at)"
            " VALUES ('CSQU3054383', '40HC', '2026-12-01T00:00:00Z')"
        )
    return path


def add(conn, kind, at, data, **kw):
    return events.append(
        conn, 1, kind, at, 1, data, recorded_at=at, **kw
    )


def read_all(conn):
    rows = conn.execute(
        "SELECT * FROM events WHERE container_id = 1 ORDER BY occurred_at, id"
    ).fetchall()
    return [events.Event.from_row(r) for r in rows]


def test_reduce_order_and_equal_time(tmp_path, db_path):
    with db.connect(db_path) as conn:
        add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "Терминал Север", "load": "empty", "condition": "ok"})
        add(conn, "ASSIGNED", "2026-12-01T08:10:00Z", {"trip": "TR-204"})
        add(conn, "LOAD_SET", "2026-12-01T08:20:00Z", {"load": "laden"})
        state = events.reduce(read_all(conn))
    assert state.location == "Терминал Север"
    assert state.load == "laden"
    assert state.trip == "TR-204"
    assert state.status == "in_use"

    e1 = events.Event(2, 1, "LOAD_SET", "2026-12-01T09:00:00Z",
                      "2026-12-01T09:00:00Z", 1, None, {"load": "empty"})
    e2 = events.Event(1, 1, "LOAD_SET", "2026-12-01T09:00:00Z",
                      "2026-12-01T09:00:00Z", 1, None, {"load": "laden"})
    state = events.reduce([e1, e2])
    assert state.load == "empty"


def test_reduce_future_relative_to_slice(db_path):
    with db.connect(db_path) as conn:
        add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "Терминал Север", "load": "empty", "condition": "ok"})
        add(conn, "ASSIGNED", "2026-12-01T08:10:00Z", {"trip": "TR-204"})
        evs = read_all(conn)
    before = events.reduce(evs, as_of="2026-12-01T08:05:00Z")
    assert before.trip is None
    assert before.status == "idle"
    after = events.reduce(evs, as_of="2026-12-01T08:15:00Z")
    assert after.trip == "TR-204"


def test_late_event_rejected(db_path):
    with db.connect(db_path) as conn:
        add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "ok"})
        with pytest.raises(events.LateEventError):
            add(conn, "ASSIGNED", "2026-11-30T23:00:00Z", {"trip": "TR-1"})


def test_request_key_replay_and_conflict(db_path):
    with db.connect(db_path) as conn:
        first = add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "ok"},
            request_key="k-1")
        again = add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "ok"},
            request_key="k-1")
        assert again.id == first.id
        count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        assert count == 1
        with pytest.raises(events.KeyConflictError):
            add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
                "location": "Б", "load": "empty", "condition": "ok"},
                request_key="k-1")


def test_empty_history_state(db_path):
    with db.connect(db_path) as conn:
        state = events.reduce(read_all(conn))
    assert state.status == "unknown"
    assert state.location is None
    assert state.tenant is None


def test_concurrent_issue_rejected(db_path):
    with db.connect(db_path) as conn:
        add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "ok"})

    barrier = threading.Barrier(2)
    results = []

    def worker(tenant):
        conn = db.connect(db_path)
        try:
            barrier.wait(timeout=10)
            with db.operation(conn):
                events.append(conn, 1, "ISSUED", "2026-12-01T09:00:00Z", 1, {
                    "tenant": tenant, "rate_kop": 1000, "free_days": 0})
            results.append("ok")
        except events.EventError:
            results.append("rejected")
        finally:
            conn.close()

    threads = [
        threading.Thread(target=worker, args=(tenant,))
        for tenant in ("ООО Демо", "ИП Второй")
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)

    assert sorted(results) == ["ok", "rejected"]
    with db.connect(db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM events WHERE kind = 'ISSUED'"
        ).fetchone()[0]
    assert count == 1


def test_replay_after_restart(db_path):
    with db.connect(db_path) as conn:
        add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "Терминал Север", "load": "empty", "condition": "ok"})
        add(conn, "ASSIGNED", "2026-12-01T08:10:00Z", {"trip": "TR-204"})
        add(conn, "ISSUED", "2026-12-01T09:00:00Z", {
            "tenant": "ООО Демо", "rate_kop": 150000, "free_days": 2})
        add(conn, "RETURNED", "2026-12-05T10:00:00Z", {
            "location": "Терминал Север", "load": "empty"})
        add(conn, "INSPECTED", "2026-12-05T10:10:00Z", {
            "description": "вмятина двери", "damaged": True})
        add(conn, "REPAIR_STARTED", "2026-12-05T10:20:00Z", {
            "contractor": "ДемоСервис"})
        add(conn, "REPAIR_FINISHED", "2026-12-05T11:00:00Z", {
            "cost_kop": 320000})
    with db.connect(db_path) as conn:
        state = events.reduce(read_all(conn))
    assert state.location == "Терминал Север"
    assert state.rent_open is False
    assert state.tenant == "ООО Демо"
    assert state.damaged is False
    assert state.repair_open is False
    assert state.repair_cost_kop == 320000
    assert state.status == "idle"


def test_transition_errors(db_path):
    with db.connect(db_path) as conn:
        with pytest.raises(events.EventError, match="возврат без выдачи"):
            add(conn, "RETURNED", "2026-12-01T08:00:00Z", {
                "location": "А", "load": "empty"})
        add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "ok"})
        with pytest.raises(events.EventError, match="завершение без начала"):
            add(conn, "REPAIR_FINISHED", "2026-12-01T08:30:00Z", {"cost_kop": 1})
        add(conn, "INSPECTED", "2026-12-01T09:00:00Z", {
            "description": "вмятина", "damaged": True})
        with pytest.raises(events.EventError, match="поврежд"):
            add(conn, "ISSUED", "2026-12-01T10:00:00Z", {
                "tenant": "Х", "rate_kop": 1, "free_days": 0})


def test_payload_validation(db_path):
    with db.connect(db_path) as conn:
        with pytest.raises(events.EventError):
            add(conn, "ISSUED", "2026-12-01T08:00:00Z", {
                "tenant": "", "rate_kop": 1, "free_days": 0})
        with pytest.raises(events.EventError):
            add(conn, "ISSUED", "2026-12-01T08:00:00Z", {
                "tenant": "Х", "rate_kop": -5, "free_days": 0})
        with pytest.raises(events.EventError):
            add(conn, "UNKNOWN_KIND", "2026-12-01T08:00:00Z", {})


def test_arrived_damaged_sets_state_and_blocks_issue(db_path):
    with db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO containers (number, type, created_at)"
            " VALUES ('MSKU1234565', '40HC', '2026-12-01T00:00:00Z')"
        )
        # сценарий 1: первое событие уже ARRIVED(damaged)
        add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "damaged"})
        state = events.reduce(read_all(conn))
        assert state.damaged is True
        assert state.condition == "damaged"
        assert state.status == "damaged"
        with pytest.raises(events.EventError, match="поврежд"):
            add(conn, "ISSUED", "2026-12-01T09:00:00Z", {
                "tenant": "Х", "rate_kop": 1, "free_days": 0})

        # сценарий 2: переход ARRIVED(ok) -> ARRIVED(damaged)
        events.append(conn, 2, "ARRIVED", "2026-12-01T08:00:00Z", 1, {
            "location": "А", "load": "empty", "condition": "ok"},
            recorded_at="2026-12-01T08:00:00Z")
        events.append(conn, 2, "ARRIVED", "2026-12-01T09:00:00Z", 1, {
            "location": "Б", "load": "laden", "condition": "damaged"},
            recorded_at="2026-12-01T09:00:00Z")
        rows = conn.execute(
            "SELECT * FROM events WHERE container_id = 2 ORDER BY occurred_at, id"
        ).fetchall()
        state = events.reduce([events.Event.from_row(r) for r in rows])
        assert state.damaged is True
        assert state.status == "damaged"
        with pytest.raises(events.EventError, match="поврежд"):
            events.append(conn, 2, "ISSUED", "2026-12-01T10:00:00Z", 1, {
                "tenant": "Х", "rate_kop": 1, "free_days": 0},
                recorded_at="2026-12-01T10:00:00Z")


def test_request_key_replay_after_restart_and_http_conflict(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    db_path = app.state.config["db_path"]
    passwords = create_accounts(db_path)
    with db.connect(db_path) as conn:
        conn.execute(
            "INSERT INTO containers (number, type, created_at)"
            " VALUES ('CSQU3054383', '40HC', '2026-12-01T00:00:00Z')"
        )

    # повтор того же request_key после переоткрытия БД: тот же id, без дубля
    with db.connect(db_path) as conn:
        first = add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "ok"},
            request_key="rk-1")
    with db.connect(db_path) as conn:
        again = add(conn, "ARRIVED", "2026-12-01T08:00:00Z", {
            "location": "А", "load": "empty", "condition": "ok"},
            request_key="rk-1")
        assert again.id == first.id
        count = conn.execute("SELECT COUNT(*) FROM events").fetchone()[0]
        assert count == 1

    # по HTTP тот же ключ с другим телом -> 409
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
        follow_redirects=False,
    )
    html = client.get("/containers/CSQU3054383").text
    marker = 'name="csrf" value="'
    csrf = html.split(marker, 1)[1].split('"', 1)[0]
    base = {
        "csrf": csrf,
        "kind": "ARRIVED",
        "occurred_at": "2026-12-02T10:00",
        "load": "empty",
        "location": "Б",
        "condition": "ok",
    }
    r1 = client.post(
        "/containers/CSQU3054383/events",
        data={**base, "request_key": "http-k1"},
        follow_redirects=False,
    )
    assert r1.status_code == 303
    r2 = client.post(
        "/containers/CSQU3054383/events",
        data={**base, "location": "В", "request_key": "http-k1"},
        follow_redirects=False,
    )
    assert r2.status_code == 409
    with db.connect(db_path) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM events WHERE request_key = 'http-k1'"
        ).fetchone()[0]
    assert count == 1
