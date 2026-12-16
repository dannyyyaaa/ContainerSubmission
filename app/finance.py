"""Финансовая аналитика только для чтения за включительный московский период."""
import sqlite3
from datetime import date, datetime, timedelta, timezone

from . import billing, events
from .summary import Period

MSK = timezone(timedelta(hours=3))
DONUT_COLORS = ("#d49a1f", "#2f9e6b", "#8a8f98", "#9a4f12")


def previous_period(period: Period) -> Period:
    end = period.start - timedelta(days=1)
    start = end - timedelta(days=(period.end - period.start).days)
    return Period(start, end)


def period_change(current: int, previous: int) -> dict:
    if previous == 0:
        return {"available": False, "arrow": "", "percent": ""}
    tenths = (abs(current - previous) * 1000 + previous // 2) // previous
    percent = (
        str(tenths // 10)
        if tenths % 10 == 0
        else f"{tenths // 10},{tenths % 10}"
    )
    return {
        "available": True,
        "arrow": "↑" if current >= previous else "↓",
        "percent": f"{percent}%",
    }


def _utc_bounds(period: Period) -> tuple[str, str]:
    def at_start(day: date) -> str:
        value = datetime.strptime(day.isoformat(), "%Y-%m-%d").replace(tzinfo=MSK)
        return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return at_start(period.start), at_start(period.end_exclusive)


def _repair_rows(
    conn: sqlite3.Connection, period: Period, as_of: str
) -> list[dict]:
    start, end = _utc_bounds(period)
    rows = conn.execute(
        "SELECT e.id AS event_id, e.occurred_at, c.number, r.cost_kop,"
        " r.contractor, i.description"
        " FROM repairs r"
        " JOIN events e ON e.id = r.finish_event_id"
        " JOIN containers c ON c.id = e.container_id"
        " JOIN inspections i ON i.id = r.inspection_id"
        " WHERE e.occurred_at >= ? AND e.occurred_at < ? AND e.occurred_at <= ?"
        " ORDER BY r.cost_kop DESC, e.occurred_at, e.id",
        (start, end, as_of),
    ).fetchall()
    return [
        {
            **dict(row),
            "finished_at": events.parse_utc(row["occurred_at"])
            .astimezone(MSK)
            .strftime("%d.%m.%Y %H:%M"),
            "finished_date": events.parse_utc(row["occurred_at"])
            .astimezone(MSK)
            .strftime("%d.%m.%Y"),
            "cost_rub": billing.format_rub(row["cost_kop"]),
        }
        for row in rows
    ]


def _charge_rows(
    conn: sqlite3.Connection, period: Period, as_of: str
) -> list[dict]:
    start, end = _utc_bounds(period)
    rows = conn.execute(
        "SELECT e.id AS event_id, e.occurred_at, c.number, ch.amount_kop,"
        " ch.total_days, ch.free_used, ch.paid_days, ch.rate_kop,"
        " json_extract(issue.payload_json, '$.tenant') AS tenant,"
        " inv.id AS invoice_id, inv.number AS invoice_number, inv.last_error"
        " FROM charges ch"
        " JOIN events e ON e.id = ch.return_event_id"
        " JOIN events issue ON issue.id = ch.issue_event_id"
        " JOIN containers c ON c.id = e.container_id"
        " LEFT JOIN invoices inv ON inv.charge_id = ch.id"
        " WHERE e.occurred_at >= ? AND e.occurred_at < ? AND e.occurred_at <= ?"
        " ORDER BY e.occurred_at, e.id",
        (start, end, as_of),
    ).fetchall()
    return [
        {
            **dict(row),
            "returned_at": events.parse_utc(row["occurred_at"])
            .astimezone(MSK)
            .strftime("%d.%m.%Y %H:%M"),
            "returned_date": events.parse_utc(row["occurred_at"])
            .astimezone(MSK)
            .strftime("%d.%m.%Y"),
            "amount_rub": billing.format_rub(row["amount_kop"]),
            "rate_rub": billing.format_rub(row["rate_kop"]),
        }
        for row in rows
    ]


def _open_rental_rows(conn: sqlite3.Connection, as_of: str) -> list[dict]:
    """Открытые аренды на срез с оценкой начисления по московским датам включительно."""
    rows = conn.execute(
        "SELECT c.number, issue.occurred_at,"
        " json_extract(issue.payload_json, '$.tenant') AS tenant,"
        " json_extract(issue.payload_json, '$.rate_kop') AS rate_kop,"
        " json_extract(issue.payload_json, '$.free_days') AS free_days"
        " FROM events issue"
        " JOIN containers c ON c.id = issue.container_id"
        " WHERE issue.kind = 'ISSUED' AND issue.occurred_at <= ?"
        " AND NOT EXISTS ("
        " SELECT 1 FROM events returned"
        " WHERE returned.container_id = issue.container_id"
        " AND returned.kind = 'RETURNED' AND returned.occurred_at <= ?"
        " AND (returned.occurred_at > issue.occurred_at"
        " OR (returned.occurred_at = issue.occurred_at"
        " AND returned.id > issue.id)))"
        " ORDER BY issue.occurred_at, issue.id",
        (as_of, as_of),
    ).fetchall()
    as_of_day = events.parse_utc(as_of).astimezone(MSK).date()
    result = []
    for row in rows:
        start = events.parse_utc(row["occurred_at"]).astimezone(MSK).date()
        total_days = (as_of_day - start).days + 1
        free_used = min(total_days, row["free_days"])
        amount_kop = (total_days - free_used) * row["rate_kop"]
        result.append(
            {
                "number": row["number"],
                "tenant": row["tenant"] or "Не указан",
                "since": start.strftime("%d.%m.%Y"),
                "total_days": total_days,
                "amount_rub": billing.format_rub(amount_kop),
            }
        )
    return result


def _open_counts(conn: sqlite3.Connection, as_of: str) -> tuple[int, int]:
    repairs = conn.execute(
        "SELECT COUNT(*) FROM repairs r"
        " JOIN events started ON started.id = r.start_event_id"
        " LEFT JOIN events finished ON finished.id = r.finish_event_id"
        " WHERE started.occurred_at <= ?"
        " AND (finished.id IS NULL OR finished.occurred_at > ?)",
        (as_of, as_of),
    ).fetchone()[0]
    rentals = conn.execute(
        "SELECT COUNT(*) FROM events issue"
        " WHERE issue.kind = 'ISSUED' AND issue.occurred_at <= ?"
        " AND NOT EXISTS ("
        " SELECT 1 FROM events returned"
        " WHERE returned.container_id = issue.container_id"
        " AND returned.kind = 'RETURNED' AND returned.occurred_at <= ?"
        " AND (returned.occurred_at > issue.occurred_at"
        " OR (returned.occurred_at = issue.occurred_at"
        " AND returned.id > issue.id)))",
        (as_of, as_of),
    ).fetchone()[0]
    return repairs, rentals


def _bar_chart(
    repair_rows: list[dict], charge_rows: list[dict], period: Period
) -> dict:
    days = (period.end - period.start).days + 1
    daily = days <= 31
    buckets = days if daily else (days + 6) // 7
    costs = [0] * buckets
    charges = [0] * buckets
    for rows, target, field in (
        (repair_rows, costs, "cost_kop"),
        (charge_rows, charges, "amount_kop"),
    ):
        for row in rows:
            day = events.parse_utc(row["occurred_at"]).astimezone(MSK).date()
            offset = (day - period.start).days
            index = offset if daily else offset // 7
            target[index] += row[field]
    maximum = max(costs + charges)
    step_width = 58 if daily else 76
    width = max(720, 84 + buckets * step_width)
    left, baseline, plot_height = 64, 204, 176
    step = (width - left - 20) // buckets
    points = []
    label_every = max(1, (buckets + 11) // 12)
    for index in range(buckets):
        start = period.start + timedelta(days=index if daily else index * 7)
        end = start if daily else min(start + timedelta(days=6), period.end)
        label = start.strftime("%d.%m") if daily else (
            f"{start.strftime('%d.%m')}–{end.strftime('%d.%m')}"
        )
        center = left + index * step + step // 2
        bar_width = max(4, min(18, int(step) // 3))
        cost_height = costs[index] * plot_height // maximum if maximum else 0
        charge_height = charges[index] * plot_height // maximum if maximum else 0
        points.append(
            {
                "label": label,
                "show_label": index % label_every == 0 or index == buckets - 1,
                "x": center,
                "cost_x": center - bar_width - 2,
                "charge_x": center + 2,
                "bar_width": bar_width,
                "cost_height": cost_height,
                "charge_height": charge_height,
                "cost_y": baseline - cost_height,
                "charge_y": baseline - charge_height,
                "cost_rub": billing.format_rub(costs[index]),
                "charge_rub": billing.format_rub(charges[index]),
            }
        )
    return {
        "title": "Затраты и начисления " + ("по дням" if daily else "по неделям"),
        "width": width,
        "height": 260,
        "baseline": baseline,
        "label_y": 232,
        "max_rub": billing.format_rub(maximum),
        "points": points,
    }


def _percent(units: int) -> str:
    return f"{units // 10},{units % 10}%"


def _contractor_rows(repair_rows: list[dict], total: int) -> list[dict]:
    grouped = {}
    for row in repair_rows:
        grouped[row["contractor"]] = grouped.get(row["contractor"], 0) + row["cost_kop"]
    ordered = sorted(grouped.items(), key=lambda item: (-item[1], item[0]))
    if not total:
        return []
    units = [amount * 1000 // total for _name, amount in ordered]
    for index in range(1000 - sum(units)):
        units[index % len(units)] += 1
    result = []
    offset = 0
    for index, ((name, amount), share) in enumerate(zip(ordered, units)):
        result.append(
            {
                "name": name,
                "amount_kop": amount,
                "amount_rub": billing.format_rub(amount),
                "share": _percent(share),
                "units": share,
                "offset": offset,
                "color": DONUT_COLORS[index % len(DONUT_COLORS)],
            }
        )
        offset += share
    return result


def _tenant_rows(charge_rows: list[dict]) -> list[dict]:
    grouped = {}
    for row in charge_rows:
        tenant = row["tenant"] or "Не указан"
        grouped[tenant] = grouped.get(tenant, 0) + row["amount_kop"]
    ordered = sorted(grouped.items(), key=lambda item: (-item[1], item[0]))
    visible = ordered[:6]
    if len(ordered) > 6:
        visible.append(("Прочие", sum(amount for _name, amount in ordered[6:])))
    maximum = max((amount for _name, amount in visible), default=0)
    return [
        {
            "name": name,
            "amount_kop": amount,
            "amount_rub": billing.format_rub(amount),
            "width": amount * 100 // maximum if maximum else 0,
            "color": "#8a8f98" if name == "Прочие" else "#2f9e6b",
        }
        for name, amount in visible
    ]


def build_report(
    conn: sqlite3.Connection, period: Period, as_of: str
) -> dict:
    repair_rows = _repair_rows(conn, period, as_of)
    charge_rows = _charge_rows(conn, period, as_of)
    previous = previous_period(period)
    previous_repairs = _repair_rows(conn, previous, as_of)
    previous_charges = _charge_rows(conn, previous, as_of)
    repair_total = sum(row["cost_kop"] for row in repair_rows)
    rental_total = sum(row["amount_kop"] for row in charge_rows)
    previous_repair_total = sum(row["cost_kop"] for row in previous_repairs)
    previous_rental_total = sum(row["amount_kop"] for row in previous_charges)
    open_repairs, open_rentals = _open_counts(conn, as_of)
    return {
        "cost_rows": repair_rows,
        "charge_rows": charge_rows,
        "repair_total_kop": repair_total,
        "rental_total_kop": rental_total,
        "repair_total_rub": billing.format_rub(repair_total),
        "rental_total_rub": billing.format_rub(rental_total),
        "repair_count": len(repair_rows),
        "return_count": len(charge_rows),
        "paid_days": sum(row["paid_days"] for row in charge_rows),
        "average_repair_rub": billing.format_rub(
            (repair_total + len(repair_rows) // 2) // len(repair_rows)
            if repair_rows
            else 0
        ),
        "repair_change": period_change(repair_total, previous_repair_total),
        "rental_change": period_change(rental_total, previous_rental_total),
        "open_repair_count": open_repairs,
        "open_rental_count": open_rentals,
        "invoice_count": sum(row["invoice_id"] is not None for row in charge_rows),
        "invoice_error_count": sum(
            bool(row["last_error"] and row["last_error"].strip())
            for row in charge_rows
        ),
        "bar_chart": _bar_chart(repair_rows, charge_rows, period),
        "contractor_rows": _contractor_rows(repair_rows, repair_total),
        "tenant_rows": _tenant_rows(charge_rows),
        "open_rental_rows": _open_rental_rows(conn, as_of),
    }
