"""Вычисляемые документы: данные берутся из начислений, ремонтов и обменов."""
import sqlite3

from . import billing

TYPE_RU = {
    "rent_act": "Акт аренды",
    "invoice": "Счёт",
    "repair_act": "Акт выполненных работ",
}
STATUS_RU = {
    "not_sent": "Не отправлен",
    "sent": "Отправлен",
    "signed": "Подписан",
    "rejected": "Отклонён",
    "error": "Ошибка отправки",
}


def _invoice_status(row) -> str:
    if row["invoice_status"] in (None, "pending"):
        return "not_sent"
    if row["invoice_status"] == "error":
        return "error"
    if row["invoice_status"] in ("signed", "paid"):
        return "signed"
    if row["invoice_status"] == "rejected":
        return "rejected"
    return "sent"


def _document(row, kind: str) -> dict:
    if kind == "invoice":
        doc_key = f"charge:{row['source_id']}:invoice"
        number = row["invoice_number"]
        status = _invoice_status(row)
        error = row["invoice_error"]
    else:
        prefix = "АКТ-А" if kind == "rent_act" else "АКТ-Р"
        source = "charge" if kind == "rent_act" else "repair"
        doc_key = f"{source}:{row['source_id']}:act"
        number = f"{prefix}-{row['source_id']}"
        status = row["edo_status"] or "not_sent"
        error = row["edo_error"]
    return {
        "doc_key": doc_key,
        "kind": kind,
        "type_ru": TYPE_RU[kind],
        "source_id": row["source_id"],
        "number": number,
        "container": row["container"],
        "counterparty": row["counterparty"],
        "amount_kop": row["amount_kop"],
        "amount_rub": billing.format_rub(row["amount_kop"]),
        "date": row["occurred_at"],
        "status": status,
        "status_ru": STATUS_RU[status],
        "external_number": row["external_number"] if kind != "invoice" else row["invoice_number"],
        "last_error": error,
    }


def list_documents(
    conn: sqlite3.Connection,
    container_id: int | None = None,
    as_of: str | None = None,
) -> list[dict]:
    charge_conditions = []
    repair_conditions = []
    params_list: list = []
    if container_id is not None:
        charge_conditions.append("ct.id = ?")
        repair_conditions.append("ct.id = ?")
        params_list.append(container_id)
    if as_of is not None:
        charge_conditions.append("returned.occurred_at <= ?")
        repair_conditions.append("finished.occurred_at <= ?")
        params_list.append(as_of)
    params = tuple(params_list)
    charge_filter = (
        "WHERE " + " AND ".join(charge_conditions) if charge_conditions else ""
    )
    repair_filter = (
        "WHERE " + " AND ".join(repair_conditions) if repair_conditions else ""
    )
    charges = conn.execute(
        "SELECT c.id AS source_id, c.amount_kop, ct.number AS container,"
        " json_extract(issue.payload_json, '$.tenant') AS counterparty,"
        " returned.occurred_at, i.number AS invoice_number, i.status AS invoice_status,"
        " i.last_error AS invoice_error, x.status AS edo_status,"
        " x.external_number, x.last_error AS edo_error"
        " FROM charges c"
        " JOIN events issue ON issue.id = c.issue_event_id"
        " JOIN events returned ON returned.id = c.return_event_id"
        " JOIN containers ct ON ct.id = issue.container_id"
        " LEFT JOIN invoices i ON i.charge_id = c.id"
        " LEFT JOIN edo_exchanges x ON x.doc_key = 'charge:' || c.id || ':act'"
        f" {charge_filter} ORDER BY returned.occurred_at, c.id",
        params,
    ).fetchall()
    repairs = conn.execute(
        "SELECT r.id AS source_id, r.cost_kop AS amount_kop, ct.number AS container,"
        " r.contractor AS counterparty, finished.occurred_at,"
        " NULL AS invoice_number, NULL AS invoice_status, NULL AS invoice_error,"
        " x.status AS edo_status, x.external_number, x.last_error AS edo_error"
        " FROM repairs r"
        " JOIN events finished ON finished.id = r.finish_event_id"
        " JOIN events started ON started.id = r.start_event_id"
        " JOIN containers ct ON ct.id = started.container_id"
        " LEFT JOIN edo_exchanges x ON x.doc_key = 'repair:' || r.id || ':act'"
        f" {repair_filter} ORDER BY finished.occurred_at, r.id",
        params,
    ).fetchall()
    result = []
    for row in charges:
        result.append(_document(row, "rent_act"))
        result.append(_document(row, "invoice"))
    result.extend(_document(row, "repair_act") for row in repairs)
    return sorted(result, key=lambda item: (item["date"], item["doc_key"]))


def get_document(conn: sqlite3.Connection, doc_key: str) -> dict | None:
    return next((item for item in list_documents(conn) if item["doc_key"] == doc_key), None)


def tenant_statement(
    conn: sqlite3.Connection,
    tenant: str,
    from_utc: str,
    to_utc_exclusive: str,
) -> list[dict]:
    """Акт сверки: все начисления арендатора с возвратом в [from_utc, to_utc_exclusive)."""
    rows = conn.execute(
        "SELECT c.id, c.total_days, c.free_used, c.paid_days,"
        " c.rate_kop, c.amount_kop, ct.number AS container,"
        " issue.occurred_at AS issued_at, returned.occurred_at AS returned_at"
        " FROM charges c"
        " JOIN events issue ON issue.id = c.issue_event_id"
        " JOIN events returned ON returned.id = c.return_event_id"
        " JOIN containers ct ON ct.id = issue.container_id"
        " WHERE json_extract(issue.payload_json, '$.tenant') = ?"
        " AND returned.occurred_at >= ? AND returned.occurred_at < ?"
        " ORDER BY returned.occurred_at, c.id",
        (tenant, from_utc, to_utc_exclusive),
    ).fetchall()
    return [
        {
            "charge_id": row["id"],
            "container": row["container"],
            "issued_at": row["issued_at"],
            "returned_at": row["returned_at"],
            "total_days": row["total_days"],
            "free_used": row["free_used"],
            "paid_days": row["paid_days"],
            "rate_kop": row["rate_kop"],
            "rate_rub": billing.format_rub(row["rate_kop"]),
            "amount_kop": row["amount_kop"],
            "amount_rub": billing.format_rub(row["amount_kop"]),
        }
        for row in rows
    ]


def tenant_names(conn: sqlite3.Connection) -> list[str]:
    """Список арендаторов из событий выдачи для подсказки в форме."""
    rows = conn.execute(
        "SELECT DISTINCT json_extract(payload_json, '$.tenant') AS tenant"
        " FROM events WHERE kind = 'ISSUED' ORDER BY tenant"
    ).fetchall()
    return [row["tenant"] for row in rows if row["tenant"]]
