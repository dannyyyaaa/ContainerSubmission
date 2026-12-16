"""Сводка и аналитика парка: общий срез состояний, события и финансы."""
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Optional

from . import events
from .status_style import STATUS_STYLE

GROUP_ORDER = ("repair", "in_use", "damaged", "idle", "unknown")
GROUP_RU = {
    "repair": "в ремонте",
    "in_use": "в работе",
    "damaged": "повреждён",
    "idle": "простой",
    "unknown": "нет данных",
}
DASHBOARD_ORDER = ("in_use", "idle", "repair", "damaged")
STATUS_COLORS = {key: style["body"] for key, style in STATUS_STYLE.items()}
EVENT_RU = {
    "ARRIVED": "Прибытие",
    "ASSIGNED": "Назначение рейса",
    "UNASSIGNED": "Снятие назначения",
    "LOAD_SET": "Изменение загрузки",
    "ISSUED": "Выдача в аренду",
    "RETURNED": "Возврат из аренды",
    "INSPECTED": "Осмотр",
    "REPAIR_STARTED": "Начало ремонта",
    "REPAIR_FINISHED": "Завершение ремонта",
}
MSK = timezone(timedelta(hours=3))
RENT_ATTENTION_DAYS = 3
IDLE_ATTENTION_DAYS = 10
REPAIR_ATTENTION_HOURS = 24
RULES_TEXT = (
    "Группы по приоритету: в ремонте; в работе (рейс или открытая аренда); "
    "повреждён без работ; простой (известен терминал, исправен, нет рейса и "
    "аренды); нет данных. Сумма групп равна парку. Затраты учитываются по "
    "событиям завершения ремонта, начисления — по возвратам. Обе даты периода "
    "включительны, события позже среза не учитываются; каждый ремонт и возврат "
    "учитывается один раз."
)


@dataclass(frozen=True)
class Period:
    start: date
    end: date

    @property
    def end_exclusive(self) -> date:
        return self.end + timedelta(days=1)


def month_period(day: date) -> Period:
    start = day.replace(day=1)
    next_month = (start + timedelta(days=32)).replace(day=1)
    return Period(start, next_month - timedelta(days=1))


def resolve_period(
    period_from: Optional[str], period_to: Optional[str], today: date
) -> tuple[Period, Optional[str]]:
    default = month_period(today)
    if not period_from and not period_to:
        return default, None
    if not period_from or not period_to:
        return default, "Укажите обе даты периода. Показан текущий месяц."
    try:
        start = datetime.strptime(period_from, "%Y-%m-%d").date()
        end = datetime.strptime(period_to, "%Y-%m-%d").date()
        if start.isoformat() != period_from or end.isoformat() != period_to:
            raise ValueError
    except ValueError:
        return default, (
            "Не удалось распознать дату. Используйте формат ГГГГ-ММ-ДД. "
            "Показан текущий месяц."
        )
    if end < start:
        return default, (
            "Дата «По» не может быть раньше даты «С». Показан текущий месяц."
        )
    if (end - start).days + 1 > 366:
        return default, (
            "Период не может быть длиннее 366 дней. Показан текущий месяц."
        )
    return Period(start, end), None


def quick_periods(today: date) -> list[dict]:
    current = month_period(today)
    previous_end = current.start - timedelta(days=1)
    previous = month_period(previous_end)
    quarter_month = ((today.month - 1) // 3) * 3 + 1
    quarter_start = today.replace(month=quarter_month, day=1)
    next_quarter = (
        quarter_start.replace(year=quarter_start.year + 1, month=1)
        if quarter_month == 10
        else quarter_start.replace(month=quarter_month + 3)
    )
    return [
        {"key": "month", "label": "Этот месяц", "period": current},
        {"key": "previous", "label": "Прошлый месяц", "period": previous},
        {
            "key": "30days",
            "label": "30 дней",
            "period": Period(today - timedelta(days=29), today),
        },
        {
            "key": "quarter",
            "label": "Квартал",
            "period": Period(quarter_start, next_quarter - timedelta(days=1)),
        },
    ]


def fleet_status_chart(rows, states: dict[int, events.State]) -> dict:
    """Кольцо только по известным состояниям; «нет данных» остаётся снаружи."""
    counts = {key: 0 for key in (*DASHBOARD_ORDER, "unknown")}
    for row in rows:
        counts[states[row["id"]].status] += 1
    known = sum(counts[key] for key in DASHBOARD_ORDER)
    units = {
        key: counts[key] * 1000 // known if known else 0
        for key in DASHBOARD_ORDER
    }
    positive = [key for key in DASHBOARD_ORDER if counts[key]]
    if positive:
        for index in range(1000 - sum(units.values())):
            units[positive[index % len(positive)]] += 1
    segments = []
    offset = 0
    for key in DASHBOARD_ORDER:
        if not counts[key]:
            continue
        segments.append({
            "key": key,
            "label": GROUP_RU[key],
            "count": counts[key],
            "units": units[key],
            "offset": offset,
            "color": STATUS_COLORS[key],
        })
        offset += units[key]
    return {
        "known": known,
        "unknown": counts["unknown"],
        "in_use_percent": (
            (counts["in_use"] * 100 + known // 2) // known if known else 0
        ),
        "segments": segments,
        "legend": [
            {
                "key": key,
                "label": GROUP_RU[key],
                "count": counts[key],
                "color": STATUS_COLORS[key],
            }
            for key in DASHBOARD_ORDER
        ],
    }


def terminal_bars(rows, states: dict[int, events.State]) -> list[dict]:
    """Терминалы по убыванию числа контейнеров: шесть строк и «прочие»."""
    counts = {}
    for row in rows:
        location = states[row["id"]].location
        if location:
            counts[location] = counts.get(location, 0) + 1
    ordered = sorted(counts.items(), key=lambda item: (-item[1], item[0]))
    visible = ordered[:6]
    if len(ordered) > 6:
        visible.append(("Прочие", sum(count for _name, count in ordered[6:])))
    maximum = max((count for _name, count in visible), default=0)
    return [
        {
            "name": name,
            "count": count,
            "width": count * 100 // maximum if maximum else 0,
            "color": (
                STATUS_COLORS["unknown"]
                if name == "Прочие"
                else STATUS_COLORS["in_use"]
            ),
        }
        for name, count in visible
    ]


def attention_items(
    conn: sqlite3.Connection,
    rows,
    states: dict[int, events.State],
    as_of: str,
    include_invoice_errors: bool = False,
) -> list[dict]:
    """Повреждения сразу, аренда и ремонт — после явных порогов длительности."""
    items = []
    ids = [row["id"] for row in rows]
    starts = {}
    last_seen = {}
    if ids:
        marks = ",".join("?" * len(ids))
        event_rows = conn.execute(
            "SELECT container_id, kind, occurred_at FROM events"
            f" WHERE container_id IN ({marks}) AND kind IN ('ISSUED', 'REPAIR_STARTED')"
            " AND occurred_at <= ? ORDER BY occurred_at, id",
            (*ids, as_of),
        ).fetchall()
        for event in event_rows:
            starts[(event["container_id"], event["kind"])] = event["occurred_at"]
        last_rows = conn.execute(
            "SELECT container_id, MAX(occurred_at) AS last_at FROM events"
            f" WHERE container_id IN ({marks}) AND occurred_at <= ?"
            " GROUP BY container_id",
            (*ids, as_of),
        ).fetchall()
        for event in last_rows:
            last_seen[event["container_id"]] = event["last_at"]
    moment = events.parse_utc(as_of)
    for row in rows:
        state = states[row["id"]]
        if state.damaged and not state.repair_open:
            items.append({"number": row["number"], "kind": "damaged",
                          "label": "Повреждён без ремонта"})
        if state.repair_open:
            started = starts.get((row["id"], "REPAIR_STARTED"))
            if started is not None:
                hours = int((moment - events.parse_utc(started)).total_seconds() // 3600)
                if hours >= REPAIR_ATTENTION_HOURS:
                    items.append({
                        "number": row["number"], "kind": "repair",
                        "label": f"Ремонт открыт {hours} ч., порог {REPAIR_ATTENTION_HOURS} ч.",
                    })
        if state.rent_open:
            started = starts.get((row["id"], "ISSUED"))
            if started is not None:
                days = (moment - events.parse_utc(started)).days
                if days >= RENT_ATTENTION_DAYS:
                    items.append({
                        "number": row["number"], "kind": "rent",
                        "label": f"Аренда открыта {days} дн., порог {RENT_ATTENTION_DAYS} дн.",
                    })
        if state.status == "idle":
            last = last_seen.get(row["id"])
            if last is not None:
                days = (moment - events.parse_utc(last)).days
                if days >= IDLE_ATTENTION_DAYS:
                    items.append({
                        "number": row["number"], "kind": "idle",
                        "label": f"Простой без рейса {days} дн., порог {IDLE_ATTENTION_DAYS} дн.",
                    })
    if include_invoice_errors:
        invoice_rows = conn.execute(
            "SELECT c.number FROM invoices i"
            " JOIN charges ch ON ch.id = i.charge_id"
            " JOIN events returned ON returned.id = ch.return_event_id"
            " JOIN containers c ON c.id = returned.container_id"
            " WHERE NULLIF(TRIM(i.last_error), '') IS NOT NULL"
            " AND returned.occurred_at <= ? ORDER BY c.number, i.id",
            (as_of,),
        ).fetchall()
        items.extend(
            {"number": row["number"], "kind": "invoice",
             "label": "Счёт с ошибкой отправки"}
            for row in invoice_rows
        )
    if ids:
        overdue_rows = conn.execute(
            "SELECT issue.container_id, re.expected_date"
            " FROM events issue"
            " JOIN rent_expectations re ON re.issue_event_id = issue.id"
            f" WHERE issue.container_id IN ({marks}) AND issue.kind = 'ISSUED'"
            " AND issue.occurred_at <= ?"
            " AND NOT EXISTS ("
            " SELECT 1 FROM events returned"
            " WHERE returned.container_id = issue.container_id"
            " AND returned.kind = 'RETURNED' AND returned.occurred_at <= ?"
            " AND (returned.occurred_at > issue.occurred_at"
            " OR (returned.occurred_at = issue.occurred_at"
            " AND returned.id > issue.id)))",
            (*ids, as_of, as_of),
        ).fetchall()
        numbers = {row["id"]: row["number"] for row in rows}
        as_of_day = moment.astimezone(MSK).date()
        for overdue in overdue_rows:
            expected = datetime.strptime(
                overdue["expected_date"], "%Y-%m-%d"
            ).date()
            days = (as_of_day - expected).days
            if days > 0:
                items.append({
                    "number": numbers[overdue["container_id"]],
                    "kind": "rent_overdue",
                    "label": f"Возврат просрочен {days} дн.",
                })
    return items


def events_14_days(conn: sqlite3.Connection, as_of: str) -> dict:
    """Четырнадцать московских календарных дней до среза, включая нули."""
    end_day = events.parse_utc(as_of).astimezone(MSK).date()
    start_day = end_day - timedelta(days=13)
    start_utc = datetime.combine(start_day, time.min, MSK).astimezone(
        timezone.utc
    ).strftime("%Y-%m-%dT%H:%M:%SZ")
    rows = conn.execute(
        "SELECT occurred_at FROM events"
        " WHERE occurred_at >= ? AND occurred_at <= ?",
        (start_utc, as_of),
    ).fetchall()
    counts = {start_day + timedelta(days=index): 0 for index in range(14)}
    for row in rows:
        day = events.parse_utc(row["occurred_at"]).astimezone(MSK).date()
        counts[day] += 1
    maximum = max(counts.values())
    points = []
    for index, (day, count) in enumerate(counts.items()):
        height = count * 140 // maximum if maximum else 0
        points.append({
            "date": day.isoformat(),
            "label": day.strftime("%d.%m"),
            "count": count,
            "x": 24 + index * 43,
            "y": 174 - height,
            "height": height,
        })
    return {"points": points, "total": sum(counts.values())}


def recent_events(conn: sqlite3.Connection, as_of: str) -> list[dict]:
    """Десять последних событий среза с московским временем и автором."""
    rows = conn.execute(
        "SELECT e.kind, e.occurred_at, c.number, u.login AS actor"
        " FROM events e JOIN containers c ON c.id = e.container_id"
        " JOIN users u ON u.id = e.actor_id"
        " WHERE e.occurred_at <= ? ORDER BY e.occurred_at DESC, e.id DESC LIMIT 10",
        (as_of,),
    ).fetchall()
    return [
        {
            "number": row["number"],
            "kind": row["kind"],
            "kind_ru": EVENT_RU.get(row["kind"], row["kind"]),
            "at_msk": events.parse_utc(row["occurred_at"]).astimezone(MSK)
            .strftime("%d.%m.%Y %H:%M"),
            "at_iso": events.parse_utc(row["occurred_at"]).astimezone(MSK)
            .isoformat(),
            "actor": row["actor"],
        }
        for row in rows
    ]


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
        state = events.reduce(by_container.get(r["id"], []), as_of)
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


def rental_charges(
    conn: sqlite3.Connection, start: str, end: str, as_of: str
) -> tuple[list, int]:
    """Начисления по возвратам за [start, end) не позднее as_of."""
    rows = conn.execute(
        "SELECT e.id AS event_id, e.occurred_at, c.number, ch.amount_kop"
        " FROM charges ch"
        " JOIN events e ON e.id = ch.return_event_id"
        " JOIN containers c ON c.id = e.container_id"
        " WHERE e.occurred_at >= ? AND e.occurred_at < ? AND e.occurred_at <= ?"
        " ORDER BY e.occurred_at, e.id",
        (start, end, as_of),
    ).fetchall()
    total = sum(r["amount_kop"] for r in rows)
    return rows, total
