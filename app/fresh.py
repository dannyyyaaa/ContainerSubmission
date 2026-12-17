"""Локальная заглушка «1С:Фреш»: создание и чтение счетов с идемпотентностью."""
import hashlib
import json
import sqlite3


class FreshError(Exception):
    """Ошибка валидации запроса к заглушке."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def body_hash(body: dict) -> str:
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def check_body(conn: sqlite3.Connection, body: dict) -> dict:
    """Сверка тела счёта с начислением в БД; возвращает нормализованный dict."""
    try:
        if type(body["charge_id"]) is not int or type(body["amount_kop"]) is not int:
            raise TypeError
        charge_id = body["charge_id"]
        container = str(body["container"])
        amount_kop = body["amount_kop"]
        currency = str(body["currency"])
    except (KeyError, TypeError):
        raise FreshError("нужны charge_id, container, amount_kop, currency")
    if currency != "RUB":
        raise FreshError("валюта должна быть RUB")
    row = conn.execute(
        "SELECT c.amount_kop, ct.number FROM charges c"
        " JOIN events e ON e.id = c.issue_event_id"
        " JOIN containers ct ON ct.id = e.container_id"
        " WHERE c.id = ?",
        (charge_id,),
    ).fetchone()
    if row is None:
        raise FreshError("начисление не найдено", status=404)
    if row["number"] != container:
        raise FreshError("контейнер не соответствует начислению")
    if row["amount_kop"] != amount_kop:
        raise FreshError("сумма не соответствует начислению")
    return {
        "charge_id": charge_id,
        "container": container,
        "amount_kop": amount_kop,
        "currency": currency,
    }


def next_number(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT COUNT(*) AS n FROM mock_receipts").fetchone()
    return f"DEMO-{row['n'] + 1:04d}"


def create_invoice(conn: sqlite3.Connection, key: str, body: dict) -> tuple[dict, int]:
    """Идемпотентное создание: тот же ключ и тело — 200, иное тело — 409."""
    digest = body_hash(body)
    prev = conn.execute(
        "SELECT body_hash, number, status FROM mock_receipts WHERE key = ?",
        (key,),
    ).fetchone()
    if prev is not None:
        if prev["body_hash"] != digest:
            raise FreshError("ключ уже использован с другим телом", status=409)
        return {"number": prev["number"], "status": prev["status"]}, 200
    checked = check_body(conn, body)
    number = next_number(conn)
    conn.execute(
        "INSERT INTO mock_receipts (key, body_hash, number, status)"
        " VALUES (?, ?, ?, ?)",
        (key, digest, number, "issued"),
    )
    return {"number": number, "status": "issued", **checked}, 201


def get_invoice(conn: sqlite3.Connection, number: str) -> dict | None:
    row = conn.execute(
        "SELECT number, status FROM mock_receipts WHERE number = ?",
        (number,),
    ).fetchone()
    if row is None:
        return None
    return {"number": row["number"], "status": row["status"]}
