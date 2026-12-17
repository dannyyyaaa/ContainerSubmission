"""Локальный провайдер Контур.Диадок и сохранение состояния обмена."""
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Protocol

import httpx

from . import auth, db, documents, events

TIMEOUT_SECONDS = 5.0
TIMEOUT_MESSAGE = "тайм-аут запроса к заглушке Контур.Диадок"
INVALID_RESPONSE_MESSAGE = "некорректный ответ заглушки Контур.Диадок"


def _response_data(response: httpx.Response) -> dict:
    if not response.headers.get("content-type", "").startswith("application/json"):
        return {}
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class DiadocError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


class EdoProvider(Protocol):
    async def send(self, document: dict, key: str) -> httpx.Response: ...

    async def get_status(self, external_number: str) -> httpx.Response: ...


def body_hash(body: dict) -> str:
    return hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()


def document_payload(document: dict) -> dict:
    return {
        "doc_key": document["doc_key"],
        "document_number": document["number"],
        "container": document["container"],
        "counterparty": document["counterparty"],
        "amount_kop": document["amount_kop"],
        "currency": "RUB",
    }


def check_body(conn: sqlite3.Connection, body: dict) -> dict:
    try:
        doc_key = str(body["doc_key"])
        number = str(body["document_number"])
        container = str(body["container"])
        counterparty = str(body["counterparty"])
        if type(body["amount_kop"]) is not int:
            raise TypeError
        amount_kop = body["amount_kop"]
        currency = str(body["currency"])
    except (KeyError, TypeError, ValueError):
        raise DiadocError(
            "нужны doc_key, document_number, container, counterparty, amount_kop, currency"
        )
    document = documents.get_document(conn, doc_key)
    if document is None or document["kind"] == "invoice":
        raise DiadocError("документ не найден", status=404)
    expected = document_payload(document)
    checked = {
        "doc_key": doc_key,
        "document_number": number,
        "container": container,
        "counterparty": counterparty,
        "amount_kop": amount_kop,
        "currency": currency,
    }
    if checked != expected:
        raise DiadocError("тело не соответствует документу")
    return checked


def next_number(conn: sqlite3.Connection) -> str:
    count = conn.execute("SELECT COUNT(*) FROM mock_diadoc_receipts").fetchone()[0]
    return f"DIADOC-{count + 1:04d}"


def create_document(conn: sqlite3.Connection, key: str, body: dict) -> tuple[dict, int]:
    digest = body_hash(body)
    previous = conn.execute(
        "SELECT body_hash, number, status FROM mock_diadoc_receipts WHERE key = ?",
        (key,),
    ).fetchone()
    if previous is not None:
        if previous["body_hash"] != digest:
            raise DiadocError("ключ уже использован с другим телом", status=409)
        return {"number": previous["number"], "status": previous["status"]}, 200
    checked = check_body(conn, body)
    number = next_number(conn)
    status = "rejected" if "отклон" in checked["counterparty"].casefold() else "sent"
    conn.execute(
        "INSERT INTO mock_diadoc_receipts (key, body_hash, number, status)"
        " VALUES (?, ?, ?, ?)",
        (key, digest, number, status),
    )
    return {"number": number, "status": status, **checked}, 201


def get_document_status(conn: sqlite3.Connection, number: str) -> dict | None:
    row = conn.execute(
        "SELECT number, status FROM mock_diadoc_receipts WHERE number = ?", (number,)
    ).fetchone()
    if row is None:
        return None
    return {
        "number": row["number"],
        "status": "rejected" if row["status"] == "rejected" else "signed",
    }


async def post_document_http(app, session_cookie: str, csrf: str, key: str, body: dict):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://diadoc-mock", timeout=TIMEOUT_SECONDS
    ) as client:
        return await client.post(
            "/mock/diadoc/documents",
            json=body,
            headers={
                "Idempotency-Key": key,
                "X-CSRF-Token": csrf,
                "Cookie": f"{auth.SESSION_COOKIE}={session_cookie}",
            },
        )


async def get_document_http(app, session_cookie: str, number: str):
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://diadoc-mock", timeout=TIMEOUT_SECONDS
    ) as client:
        return await client.get(
            f"/mock/diadoc/documents/{number}",
            headers={"Cookie": f"{auth.SESSION_COOKIE}={session_cookie}"},
        )


class MockDiadocProvider:
    def __init__(self, app, user, session_cookie: str):
        self.app = app
        self.user = user
        self.session_cookie = session_cookie

    async def send(self, document: dict, key: str) -> httpx.Response:
        return await post_document_http(
            self.app, self.session_cookie, self.user["csrf"], key, document_payload(document)
        )

    async def get_status(self, external_number: str) -> httpx.Response:
        return await get_document_http(self.app, self.session_cookie, external_number)


def _save_result(
    db_path: Path,
    doc_key: str,
    status: str,
    error: str | None,
    external_number: str | None = None,
) -> None:
    conn = db.connect(db_path)
    try:
        with db.operation(conn):
            conn.execute(
                "UPDATE edo_exchanges SET status = ?, external_number ="
                " COALESCE(?, external_number), last_error = ?, updated_at = ?"
                " WHERE doc_key = ?",
                (status, external_number, error, events.utc_now(), doc_key),
            )
    finally:
        conn.close()


async def send_document(
    app, db_path: Path, user, session_cookie: str, doc_key: str,
    provider: EdoProvider | None = None,
) -> tuple[str | None, str | None]:
    conn = db.connect(db_path)
    try:
        with db.operation(conn):
            document = documents.get_document(conn, doc_key)
            if document is None or document["kind"] == "invoice":
                return None, "документ не найден"
            key = f"diadoc-{doc_key}"
            previous = conn.execute(
                "SELECT idempotency_key FROM edo_exchanges WHERE doc_key = ?", (doc_key,)
            ).fetchone()
            if previous is None:
                conn.execute(
                    "INSERT INTO edo_exchanges"
                    " (doc_key, idempotency_key, provider, status, updated_at)"
                    " VALUES (?, ?, 'diadoc', 'not_sent', ?)",
                    (doc_key, key, events.utc_now()),
                )
            else:
                key = previous["idempotency_key"]
    finally:
        conn.close()
    provider = provider or MockDiadocProvider(app, user, session_cookie)
    try:
        response = await provider.send(document, key)
    except httpx.TimeoutException:
        _save_result(db_path, doc_key, "error", TIMEOUT_MESSAGE)
        return None, TIMEOUT_MESSAGE
    data = _response_data(response)
    if response.status_code in (200, 201):
        number = data.get("number")
        status = data.get("status")
        if not all(isinstance(value, str) and value for value in (number, status)):
            _save_result(db_path, doc_key, "error", INVALID_RESPONSE_MESSAGE)
            return None, INVALID_RESPONSE_MESSAGE
        _save_result(db_path, doc_key, status, None, number)
        return number, None
    message = data.get("error")
    if not isinstance(message, str) or not message:
        message = f"HTTP {response.status_code}"
    _save_result(db_path, doc_key, "error", message)
    return None, message


async def refresh_document(
    app, db_path: Path, user, session_cookie: str, doc_key: str,
    provider: EdoProvider | None = None,
) -> tuple[str | None, str | None]:
    conn = db.connect(db_path)
    try:
        exchange = conn.execute(
            "SELECT external_number FROM edo_exchanges WHERE doc_key = ?", (doc_key,)
        ).fetchone()
    finally:
        conn.close()
    if exchange is None or exchange["external_number"] is None:
        return None, "документ ещё не отправлен"
    provider = provider or MockDiadocProvider(app, user, session_cookie)
    try:
        response = await provider.get_status(exchange["external_number"])
    except httpx.TimeoutException:
        _save_result(db_path, doc_key, "error", TIMEOUT_MESSAGE)
        return None, TIMEOUT_MESSAGE
    data = _response_data(response)
    if response.status_code == 200:
        status = data.get("status")
        if not isinstance(status, str) or not status:
            _save_result(db_path, doc_key, "error", INVALID_RESPONSE_MESSAGE)
            return None, INVALID_RESPONSE_MESSAGE
        _save_result(db_path, doc_key, status, None)
        return status, None
    message = data.get("error")
    if not isinstance(message, str) or not message:
        message = f"HTTP {response.status_code}"
    _save_result(db_path, doc_key, "error", message)
    return None, message
