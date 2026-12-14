"""Сводка парка: группы состояний на момент T и расходы на ремонт за период."""
import sqlite3

from . import events

GROUP_ORDER = ("repair", "in_use", "damaged", "idle", "unknown")
GROUP_RU = {
    "repair": "в ремонте",
    "in_use": "в работе",
    "damaged": "повреждён",
    "idle": "простой",
    "unknown": "нет данных",
}
RULES_TEXT = (
    "Группы по приоритету: в ремонте; в работе (рейс или открытая аренда); "
    "повреждён без работ; простой (известен терминал, исправен, нет рейса и "
    "аренды); нет данных. Сумма групп равна парку. Расходы учитываются по "
    "событиям завершения ремонта за период [начало, конец) не позднее момента "
    "среза, один раз на ремонт; открытый ремонт затрат не создаёт."
)


def fleet_groups(conn: sqlite3.Connection, as_of: str) -> dict:
    """Группы состояний на as_of из общей проекции reduce, пакетное чтение."""
    rows = conn.execute(
        "SELECT id, number FROM containers WHERE created_at <= ? ORDER BY number",
        (as_of,),
    ).fetchall()
    groups = {key: [] for key in GROUP_ORDER}
    if not rows:
        return groups
    ids = [r["id"] for r in rows]
    marks = ",".join("?" * len(ids))
    ev_rows = conn.execute(
        f"SELECT * FROM events WHERE container_id IN ({marks})"
        " AND occurred_at <= ? ORDER BY occurred_at, id",
        (*ids, as_of),
    ).fetchall()
    by_container: dict[int, list] = {}
    for row in ev_rows:
        by_container.setdefault(row["container_id"], []).append(
            events.Event.from_row(row)
        )
    for r in rows:
        state = events.reduce(by_container.get(r["id"], []))
        groups[state.status].append(r["number"])
    return groups


def repair_costs(
    conn: sqlite3.Connection, start: str, end: str, as_of: str
) -> tuple[list, int]:
    """Завершённые ремонты за [start, end) не позднее as_of, один раз на ремонт."""
    rows = conn.execute(
        "SELECT e.id AS event_id, e.occurred_at, c.number, r.cost_kop"
        " FROM repairs r"
        " JOIN events e ON e.id = r.finish_event_id"
        " JOIN containers c ON c.id = e.container_id"
        " WHERE e.occurred_at >= ? AND e.occurred_at < ? AND e.occurred_at <= ?"
        " ORDER BY e.occurred_at, e.id",
        (start, end, as_of),
    ).fetchall()
    total = sum(r["cost_kop"] for r in rows)
    return rows, total
