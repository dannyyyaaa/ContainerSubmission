"""Внимание: простой без рейса дольше IDLE_ATTENTION_DAYS."""
from app import db, events, summary


def _setup(tmp_path):
    path = tmp_path / "idle.db"
    db.init_db(path)
    conn = db.connect(path)
    with db.operation(conn):
        actor = conn.execute(
            "INSERT INTO users (login, password_hash, role)"
            " VALUES ('synthetic', 'x', 'dispatcher')"
        ).lastrowid
        for cid, number in ((1, "TEST000001"), (2, "TEST000002")):
            conn.execute(
                "INSERT INTO containers (id, number, type, created_at)"
                " VALUES (?, ?, '40HC', '2026-12-01T00:00:00Z')",
                (cid, number),
            )
        events.append(conn, 1, "ARRIVED", "2026-12-01T06:00:00Z", actor, {
            "location": "Терминал Север", "load": "empty", "condition": "ok",
        })
        events.append(conn, 2, "ARRIVED", "2026-12-01T06:00:00Z", actor, {
            "location": "Терминал Север", "load": "empty", "condition": "ok",
        })
        events.append(conn, 2, "ASSIGNED", "2026-12-01T07:00:00Z", actor, {
            "trip": "TR-204",
        })
    return conn


def _states(conn, rows):
    return {
        row["id"]: events.reduce([
            events.Event.from_row(event) for event in conn.execute(
                "SELECT * FROM events WHERE container_id = ?", (row["id"],)
            ).fetchall()
        ]) for row in rows
    }


def test_idle_attention_after_threshold(tmp_path):
    conn = _setup(tmp_path)
    rows = [{"id": 1, "number": "TEST000001"}, {"id": 2, "number": "TEST000002"}]
    try:
        states = _states(conn, rows)
        early = summary.attention_items(
            conn, rows, states, "2026-12-10T05:59:00Z"
        )
        on_threshold = summary.attention_items(
            conn, rows, states, "2026-12-11T06:00:00Z"
        )
        later = summary.attention_items(
            conn, rows, states, "2026-12-21T06:00:00Z"
        )
    finally:
        conn.close()
    assert early == []
    assert on_threshold == [{
        "number": "TEST000001", "kind": "idle",
        "label": f"Простой без рейса 10 дн., порог {summary.IDLE_ATTENTION_DAYS} дн.",
    }]
    assert later == [{
        "number": "TEST000001", "kind": "idle",
        "label": f"Простой без рейса 20 дн., порог {summary.IDLE_ATTENTION_DAYS} дн.",
    }]
