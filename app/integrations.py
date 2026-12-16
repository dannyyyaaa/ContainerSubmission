"""Реестр локальных интеграций и сводка сохранённых операций."""
import sqlite3

PROVIDERS = (
    {
        "key": "fresh",
        "name": "1С:Фреш",
        "purpose": "Отправка счетов и получение их статуса",
        "mode": "демо-заглушка",
    },
    {
        "key": "diadoc",
        "name": "Контур.Диадок",
        "purpose": "Обмен актами аренды и выполненных работ",
        "mode": "демо-заглушка",
    },
)


def build_registry(conn: sqlite3.Connection) -> list[dict]:
    fresh = conn.execute(
        "SELECT COUNT(*) AS operations,"
        " (SELECT number FROM invoices ORDER BY id DESC LIMIT 1) AS last_operation,"
        " (SELECT last_error FROM invoices WHERE last_error IS NOT NULL"
        " ORDER BY id DESC LIMIT 1) AS last_error FROM invoices"
    ).fetchone()
    diadoc = conn.execute(
        "SELECT COUNT(*) AS operations,"
        " (SELECT external_number FROM edo_exchanges ORDER BY updated_at DESC, id DESC LIMIT 1)"
        " AS last_operation,"
        " (SELECT last_error FROM edo_exchanges WHERE last_error IS NOT NULL"
        " ORDER BY updated_at DESC, id DESC LIMIT 1) AS last_error FROM edo_exchanges"
    ).fetchone()
    stats = {"fresh": fresh, "diadoc": diadoc}
    return [
        {
            **provider,
            "operations": stats[provider["key"]]["operations"],
            "last_operation": stats[provider["key"]]["last_operation"] or "—",
            "last_error": stats[provider["key"]]["last_error"],
        }
        for provider in PROVIDERS
    ]
