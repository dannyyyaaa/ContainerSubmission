import sqlite3

import pytest

from app import db
from app.main import create_app


def make_db(tmp_path):
    path = tmp_path / "data" / "demo.db"
    db.init_db(path)
    return path


def test_reinit_keeps_data(tmp_path):
    path = make_db(tmp_path)
    with db.connect(path) as conn:
        conn.execute(
            "INSERT INTO containers (number, type, created_at) VALUES (?, ?, ?)",
            ("CSQU3054383", "40HC", "2026-12-01T05:00:00Z"),
        )
    db.init_db(path)
    with db.connect(path) as conn:
        row = conn.execute(
            "SELECT number, type FROM containers WHERE number = ?",
            ("CSQU3054383",),
        ).fetchone()
    assert row["number"] == "CSQU3054383"
    assert row["type"] == "40HC"


def test_pragmas_on_each_connection(tmp_path):
    path = make_db(tmp_path)
    with db.connect(path) as conn:
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] > 0


def test_unique_container_number(tmp_path):
    path = make_db(tmp_path)
    with db.connect(path) as conn:
        conn.execute(
            "INSERT INTO containers (number, type, created_at) VALUES ('A', '20', '2026-12-01T00:00:00Z')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO containers (number, type, created_at) VALUES ('A', '40', '2026-12-01T00:00:00Z')"
            )


def test_foreign_key_violation_rejected(tmp_path):
    path = make_db(tmp_path)
    with db.connect(path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO events (container_id, kind, occurred_at, recorded_at, actor_id, payload_json)"
                " VALUES (999, 'ARRIVED', '2026-12-01T05:00:00Z', '2026-12-01T05:00:00Z', 1, '{}')"
            )


def test_operation_rollback_on_error(tmp_path):
    path = make_db(tmp_path)
    with db.connect(path) as conn:
        with pytest.raises(sqlite3.IntegrityError):
            with db.operation(conn):
                conn.execute(
                    "INSERT INTO containers (number, type, created_at) VALUES ('B', '20', '2026-12-01T00:00:00Z')"
                )
                conn.execute(
                    "INSERT INTO containers (number, type, created_at) VALUES ('B', '40', '2026-12-01T00:00:00Z')"
                )
    with db.connect(path) as conn:
        count = conn.execute("SELECT COUNT(*) FROM containers").fetchone()[0]
    assert count == 0


def seed_event(conn):
    conn.execute(
        "INSERT INTO users (login, password_hash, role) VALUES ('u', 'h', 'dispatcher')"
    )
    conn.execute(
        "INSERT INTO containers (number, type, created_at) VALUES ('C', '20', '2026-12-01T00:00:00Z')"
    )
    conn.execute(
        "INSERT INTO events (container_id, kind, occurred_at, recorded_at, actor_id, reason, payload_json)"
        " VALUES (1, 'ARRIVED', '2026-12-01T05:00:00Z', '2026-12-01T05:00:00Z', 1, 'n/a', '{}')"
    )


def test_events_update_forbidden(tmp_path):
    path = make_db(tmp_path)
    with db.connect(path) as conn:
        seed_event(conn)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("UPDATE events SET kind = 'UNASSIGNED' WHERE id = 1")


def test_events_delete_forbidden(tmp_path):
    path = make_db(tmp_path)
    with db.connect(path) as conn:
        seed_event(conn)
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute("DELETE FROM events WHERE id = 1")


def test_app_startup_creates_db_and_keeps_data(tmp_path):
    data_dir = tmp_path / "data"
    app1 = create_app({"env": "test", "data_dir": data_dir})
    with db.connect(app1.state.config["db_path"]) as conn:
        conn.execute(
            "INSERT INTO containers (number, type, created_at) VALUES ('D', '20', '2026-12-01T00:00:00Z')"
        )
    app2 = create_app({"env": "test", "data_dir": data_dir})
    with db.connect(app2.state.config["db_path"]) as conn:
        count = conn.execute(
            "SELECT COUNT(*) FROM containers WHERE number = 'D'"
        ).fetchone()[0]
    assert count == 1
