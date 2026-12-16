"""Начисление аренды v1: расчёт по паре событий ISSUED/RETURNED и запись charge."""
import sqlite3
from datetime import datetime, timedelta, timezone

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


def save_expectation(
    conn: sqlite3.Connection, issue_event_id: int, expected_date: str
) -> None:
    """Ожидаемая дата возврата для выдачи; повтор не меняет запись."""
    conn.execute(
        "INSERT OR IGNORE INTO rent_expectations (issue_event_id, expected_date)"
        " VALUES (?, ?)",
        (issue_event_id, expected_date),
    )


def open_rent_forecast(
    conn: sqlite3.Connection, container_id: int, as_of: str
) -> dict | None:
    """Открытая аренда контейнера на срез: дни по московским датам включительно."""
    row = conn.execute(
        "SELECT e.id, e.occurred_at,"
        " json_extract(e.payload_json, '$.rate_kop') AS rate_kop,"
        " json_extract(e.payload_json, '$.free_days') AS free_days,"
        " re.expected_date"
        " FROM events e"
        " LEFT JOIN rent_expectations re ON re.issue_event_id = e.id"
        " WHERE e.container_id = ? AND e.kind = 'ISSUED' AND e.occurred_at <= ?"
        " AND NOT EXISTS ("
        " SELECT 1 FROM events returned"
        " WHERE returned.container_id = e.container_id"
        " AND returned.kind = 'RETURNED' AND returned.occurred_at <= ?"
        " AND (returned.occurred_at > e.occurred_at"
        " OR (returned.occurred_at = e.occurred_at"
        " AND returned.id > e.id)))"
        " ORDER BY e.occurred_at DESC, e.id DESC LIMIT 1",
        (container_id, as_of, as_of),
    ).fetchone()
    if row is None:
        return None
    as_of_day = events.parse_utc(as_of).astimezone(MSK).date()
    start = events.parse_utc(row["occurred_at"]).astimezone(MSK).date()
    total_days = (as_of_day - start).days + 1
    free_used = min(total_days, row["free_days"])
    amount_kop = (total_days - free_used) * row["rate_kop"]
    forecast = {
        "total_days": total_days,
        "amount_kop": amount_kop,
        "amount_rub": format_rub(amount_kop),
        "expected_date": None,
        "overdue_days": 0,
    }
    if row["expected_date"]:
        expected = datetime.strptime(row["expected_date"], "%Y-%m-%d").date()
        forecast["expected_date"] = expected.strftime("%d.%m.%Y")
        forecast["overdue_days"] = max(0, (as_of_day - expected).days)
    return forecast
