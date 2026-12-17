"""Обмен с заглушкой «1С:Фреш»: реальные HTTP-вызовы mock через ASGI-транспорт.

Сессия и CSRF текущего бухгалтера передаются в запрос. Транзакция БД не
удерживается во время HTTP-запроса: фиксация ключа — до вызова, сохранение
номера, статуса и ошибки — после. Один ключ идемпотентности на начисление.
"""
import sqlite3
from pathlib import Path

import httpx

from . import auth, db

TIMEOUT_SECONDS = 5.0
TIMEOUT_MESSAGE = "тайм-аут запроса к заглушке 1С:Фреш"
INVALID_RESPONSE_MESSAGE = "некорректный ответ заглушки 1С:Фреш"


def _response_data(response: httpx.Response) -> dict:
    if not response.headers.get("content-type", "").startswith("application/json"):
        return {}
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def invoice_key(charge_id: int) -> str:
    """Детерминированный ключ: один на начисление, переживает перезапуск."""
    return f"charge-{charge_id}"


def invoice_for(conn: sqlite3.Connection, charge_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM invoices WHERE charge_id = ?", (charge_id,)
    ).fetchone()


def charge_payload(conn: sqlite3.Connection, charge_id: int) -> dict | None:
    """Тело счёта, сверяемое mock с БД; None, если начисления нет."""
    row = conn.execute(
        "SELECT c.id, c.amount_kop, ct.number FROM charges c"
        " JOIN events e ON e.id = c.issue_event_id"
        " JOIN containers ct ON ct.id = e.container_id"
        " WHERE c.id = ?",
        (charge_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "charge_id": row["id"],
        "container": row["number"],
        "amount_kop": row["amount_kop"],
        "currency": "RUB",
    }


def container_number_for_charge(
    conn: sqlite3.Connection, charge_id: int
) -> str | None:
    row = conn.execute(
        "SELECT ct.number FROM charges c"
        " JOIN events e ON e.id = c.issue_event_id"
        " JOIN containers ct ON ct.id = e.container_id"
        " WHERE c.id = ?",
        (charge_id,),
    ).fetchone()
    return row["number"] if row else None


def _save_result(
    db_path: Path,
    charge_id: int,
    *,
    number: str | None,
    status: str,
    error: str | None,
) -> None:
    conn = db.connect(db_path)
    try:
        with db.operation(conn):
            conn.execute(
                "UPDATE invoices SET number = COALESCE(?, number), status = ?,"
                " last_error = ? WHERE charge_id = ?",
                (number, status, error, charge_id),
            )
    finally:
        conn.close()


async def post_invoice_http(
    app, session_cookie: str, csrf: str, key: str, body: dict
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://fresh-mock", timeout=TIMEOUT_SECONDS
    ) as client:
        return await client.post(
            "/mock/fresh/invoices",
            json=body,
            headers={
                "Idempotency-Key": key,
                "X-CSRF-Token": csrf,
                "Cookie": f"{auth.SESSION_COOKIE}={session_cookie}",
            },
        )


async def get_invoice_http(
    app, session_cookie: str, number: str
) -> httpx.Response:
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://fresh-mock", timeout=TIMEOUT_SECONDS
    ) as client:
        return await client.get(
            f"/mock/fresh/invoices/{number}",
            headers={"Cookie": f"{auth.SESSION_COOKIE}={session_cookie}"},
        )


async def send_invoice(
    app, db_path: Path, user, session_cookie: str, charge_id: int
) -> tuple[str | None, str | None]:
    """Кнопка «Отправить». Возвращает (номер, ошибка) для показа в карточке."""
    conn = db.connect(db_path)
    try:
        with db.operation(conn):
            body = charge_payload(conn, charge_id)
            if body is None:
                return None, "начисление не найдено"
            key = invoice_key(charge_id)
            prev = invoice_for(conn, charge_id)
            if prev is None:
                conn.execute(
                    "INSERT INTO invoices (charge_id, key, status) VALUES (?, ?, ?)",
                    (charge_id, key, "pending"),
                )
            else:
                key = prev["key"]
    finally:
        conn.close()
    try:
        response = await post_invoice_http(
            app, session_cookie, user["csrf"], key, body
        )
    except httpx.TimeoutException:
        _save_result(
            db_path, charge_id, number=None, status="error", error=TIMEOUT_MESSAGE
        )
        return None, TIMEOUT_MESSAGE
    data = _response_data(response)
    if response.status_code in (200, 201):
        number = data.get("number")
        status = data.get("status")
        if not all(isinstance(value, str) and value for value in (number, status)):
            _save_result(
                db_path, charge_id, number=None, status="error",
                error=INVALID_RESPONSE_MESSAGE,
            )
            return None, INVALID_RESPONSE_MESSAGE
        _save_result(
            db_path,
            charge_id,
            number=number,
            status=status,
            error=None,
        )
        return number, None
    message = data.get("error")
    if not isinstance(message, str) or not message:
        message = f"HTTP {response.status_code}"
    _save_result(db_path, charge_id, number=None, status="error", error=message)
    return None, message


async def refresh_status(
    app, db_path: Path, user, session_cookie: str, charge_id: int
) -> tuple[str | None, str | None]:
    """Кнопка «Обновить статус». Возвращает (статус, ошибка)."""
    conn = db.connect(db_path)
    try:
        invoice = invoice_for(conn, charge_id)
    finally:
        conn.close()
    if invoice is None or invoice["number"] is None:
        return None, "счёт ещё не отправлен"
    try:
        response = await get_invoice_http(app, session_cookie, invoice["number"])
    except httpx.TimeoutException:
        _save_result(
            db_path, charge_id, number=None, status="error", error=TIMEOUT_MESSAGE
        )
        return None, TIMEOUT_MESSAGE
    data = _response_data(response)
    if response.status_code == 200:
        status = data.get("status")
        if not isinstance(status, str) or not status:
            _save_result(
                db_path, charge_id, number=None, status="error",
                error=INVALID_RESPONSE_MESSAGE,
            )
            return None, INVALID_RESPONSE_MESSAGE
        _save_result(db_path, charge_id, number=None, status=status, error=None)
        return status, None
    message = data.get("error")
    if not isinstance(message, str) or not message:
        message = f"HTTP {response.status_code}"
    _save_result(db_path, charge_id, number=None, status="error", error=message)
    return None, message
