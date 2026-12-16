"""Начисление аренды v1: расчёт по паре событий ISSUED/RETURNED и запись charge."""
import sqlite3
from datetime import timedelta, timezone

from . import events

RULE_VERSION = "v1"
MSK = timezone(timedelta(hours=3))


class ChargeError(events.EventError):
    """Ошибка расчёта или записи начисления."""


def calc_v1(issue: events.Event, returned: events.Event) -> dict:
    """Дни по московским календарным датам включительно, сумма в копейках."""
    if issue.kind != "ISSUED" or returned.kind != "RETURNED":
        raise ChargeError("нужна пара событий ISSUED и RETURNED")
    start = events.parse_utc(issue.occurred_at).astimezone(MSK).date()
    end = events.parse_utc(returned.occurred_at).astimezone(MSK).date()
    total_days = (end - start).days + 1
    if total_days <= 0:
        raise ChargeError("дата возврата раньше даты выдачи")
    rate_kop = issue.payload["rate_kop"]
    free_used = min(total_days, issue.payload["free_days"])
    paid_days = total_days - free_used
    amount_kop = paid_days * rate_kop
    if amount_kop > events.MAX_SQLITE_INT:
        raise ChargeError("сумма начисления превышает допустимый предел")
    return {
        "total_days": total_days,
        "free_used": free_used,
        "paid_days": paid_days,
        "rate_kop": rate_kop,
        "amount_kop": amount_kop,
    }


def latest_issue(conn: sqlite3.Connection, container_id: int) -> events.Event:
    row = conn.execute(
        "SELECT * FROM events WHERE container_id = ? AND kind = 'ISSUED'"
        " ORDER BY occurred_at DESC, id DESC LIMIT 1",
        (container_id,),
    ).fetchone()
    if row is None:
        raise ChargeError("нет выдачи для начисления")
    return events.Event.from_row(row)


def record_charge(
    conn: sqlite3.Connection, issue: events.Event, returned: events.Event
) -> sqlite3.Row:
    """Фиксация начисления в общей транзакции возврата; повтор — прежняя запись."""
    prev = conn.execute(
        "SELECT * FROM charges WHERE issue_event_id = ?", (issue.id,)
    ).fetchone()
    if prev is not None:
        return prev
    parts = calc_v1(issue, returned)
    conn.execute(
        "INSERT INTO charges (issue_event_id, return_event_id, total_days,"
        " free_used, paid_days, rate_kop, amount_kop, rule_version)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            issue.id,
            returned.id,
            parts["total_days"],
            parts["free_used"],
            parts["paid_days"],
            parts["rate_kop"],
            parts["amount_kop"],
            RULE_VERSION,
        ),
    )
    return conn.execute(
        "SELECT * FROM charges WHERE issue_event_id = ?", (issue.id,)
    ).fetchone()


def charge_for_return(
    conn: sqlite3.Connection, return_event_id: int
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM charges WHERE return_event_id = ?", (return_event_id,)
    ).fetchone()


def charges_for(
    conn: sqlite3.Connection, container_id: int, as_of: str | None = None
) -> list:
    params: tuple = (container_id,)
    slice_filter = ""
    if as_of is not None:
        slice_filter = " AND returned.occurred_at <= ?"
        params = (container_id, as_of)
    return conn.execute(
        "SELECT c.* FROM charges c"
        " JOIN events issue ON issue.id = c.issue_event_id"
        " JOIN events returned ON returned.id = c.return_event_id"
        " WHERE issue.container_id = ?" + slice_filter + " ORDER BY c.id",
        params,
    ).fetchall()


def format_rub(kop: int) -> str:
    return f"{kop // 100:,}".replace(",", " ") + f",{kop % 100:02d}"
