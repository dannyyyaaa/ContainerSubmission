"""Ремонт из осмотра: старт и завершение со связями в repairs."""
import json
import sqlite3
from decimal import Decimal, InvalidOperation

from . import events


class RepairError(events.EventError):
    """Ошибка операции ремонта."""


def parse_cost_kop(value: str) -> int:
    """Стоимость в рублях из строки через Decimal, максимум два знака, в копейки."""
    try:
        cost = Decimal(value.strip())
    except (InvalidOperation, ValueError):
        raise RepairError("стоимость: нужно число в рублях")
    if not cost.is_finite():
        raise RepairError("стоимость: нужно конечное число в рублях")
    if cost < 0:
        raise RepairError("стоимость не может быть отрицательной")
    kop = cost * 100
    if kop != kop.to_integral_value():
        raise RepairError("стоимость: не больше двух знаков после запятой")
    return int(kop)


def latest_damaged_inspection(
    conn: sqlite3.Connection, container_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT i.id FROM inspections i JOIN events e ON e.id = i.event_id"
        " WHERE e.container_id = ?"
        " AND json_extract(e.payload_json, '$.damaged') = 1"
        " ORDER BY e.occurred_at DESC, e.id DESC LIMIT 1",
        (container_id,),
    ).fetchone()


def open_repair(conn: sqlite3.Connection, container_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT r.* FROM repairs r JOIN events e ON e.id = r.start_event_id"
        " WHERE e.container_id = ? AND r.finish_event_id IS NULL",
        (container_id,),
    ).fetchone()


def start_repair(
    conn: sqlite3.Connection,
    container_id: int,
    occurred_at: str,
    actor_id: int,
    contractor: str,
    reason: str | None = None,
    request_key: str | None = None,
) -> events.Event:
    """REPAIR_STARTED и строка repairs в общей транзакции вызывающего."""
    insp = latest_damaged_inspection(conn, container_id)
    if insp is None:
        raise RepairError("нет осмотра с дефектом: ремонт не из чего открыть")
    rows = conn.execute(
        "SELECT * FROM events WHERE container_id = ? ORDER BY occurred_at, id",
        (container_id,),
    ).fetchall()
    state = events.reduce([events.Event.from_row(r) for r in rows])
    if not state.damaged:
        raise RepairError("контейнер не повреждён: ремонт не нужен")
    event = events.append(
        conn,
        container_id,
        "REPAIR_STARTED",
        occurred_at,
        actor_id,
        {"contractor": contractor},
        reason=reason,
        request_key=request_key,
    )
    exists = conn.execute(
        "SELECT id FROM repairs WHERE start_event_id = ?", (event.id,)
    ).fetchone()
    if exists is None:
        conn.execute(
            "INSERT INTO repairs (start_event_id, inspection_id, contractor)"
            " VALUES (?, ?, ?)",
            (event.id, insp["id"], contractor),
        )
    return event


def finish_repair(
    conn: sqlite3.Connection,
    container_id: int,
    occurred_at: str,
    actor_id: int,
    cost_kop: int,
    reason: str | None = None,
    request_key: str | None = None,
) -> events.Event:
    """REPAIR_FINISHED и закрытие repairs в общей транзакции вызывающего."""
    if request_key is not None:
        prev = conn.execute(
            "SELECT * FROM events WHERE request_key = ?", (request_key,)
        ).fetchone()
        if prev is not None:
            linked = conn.execute(
                "SELECT id FROM repairs WHERE finish_event_id = ?", (prev["id"],)
            ).fetchone()
            if linked is not None:
                prev_payload = json.loads(prev["payload_json"])
                if (
                    prev["container_id"] == container_id
                    and prev["kind"] == "REPAIR_FINISHED"
                    and prev["occurred_at"] == occurred_at
                    and prev_payload.get("cost_kop") == cost_kop
                ):
                    return events.Event.from_row(prev)
                raise events.KeyConflictError(
                    "ключ уже использован с другими параметрами завершения ремонта"
                )
    repair = open_repair(conn, container_id)
    if repair is None:
        raise RepairError("нет открытого ремонта")
    event = events.append(
        conn,
        container_id,
        "REPAIR_FINISHED",
        occurred_at,
        actor_id,
        {"cost_kop": cost_kop},
        reason=reason,
        request_key=request_key,
    )
    exists = conn.execute(
        "SELECT id FROM repairs WHERE finish_event_id = ?", (event.id,)
    ).fetchone()
    if exists is None:
        conn.execute(
            "UPDATE repairs SET finish_event_id = ?, cost_kop = ? WHERE id = ?",
            (event.id, cost_kop, repair["id"]),
        )
    return event


def repairs_for(conn: sqlite3.Connection, container_id: int) -> list:
    return conn.execute(
        "SELECT r.*, s.occurred_at AS started_at, f.occurred_at AS finished_at"
        " FROM repairs r"
        " JOIN events s ON s.id = r.start_event_id"
        " LEFT JOIN events f ON f.id = r.finish_event_id"
        " WHERE s.container_id = ? ORDER BY r.id",
        (container_id,),
    ).fetchall()
