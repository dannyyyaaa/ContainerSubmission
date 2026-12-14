"""Создание локальных демо-аккаунтов четырёх ролей.

Пароли генерируются случайно и записываются только в var/accounts.txt,
в консоль и журнал не выводятся.
"""

import argparse
import secrets
import sqlite3
from pathlib import Path

from app import auth, db

ROLES = ["dispatcher", "manager", "terminal", "accountant"]

ROLE_NAMES = {
    "dispatcher": "Диспетчер",
    "manager": "Менеджер",
    "terminal": "Терминал",
    "accountant": "Бухгалтер",
}


def create_accounts(db_path: Path | str) -> dict[str, str]:
    """Создаёт отсутствующие аккаунты ролей. Возвращает {роль: пароль} новых."""
    db.init_db(db_path)
    created: dict[str, str] = {}
    with db.connect(db_path) as conn, db.operation(conn):
        for role in ROLES:
            exists = conn.execute(
                "SELECT 1 FROM users WHERE login = ?", (role,)
            ).fetchone()
            if exists:
                continue
            password = secrets.token_urlsafe(12)
            conn.execute(
                "INSERT INTO users (login, password_hash, role) VALUES (?, ?, ?)",
                (role, auth.hash_password(password), role),
            )
            created[role] = password
    return created


def write_accounts_file(path: Path | str, accounts: dict[str, str]) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# Локальные демо-аккаунты. Не передавайте файл третьим лицам."]
    for role in ROLES:
        if role in accounts:
            lines.append(f"{role} ({ROLE_NAMES[role]}): {accounts[role]}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="var/demo.db", help="путь к БД")
    parser.add_argument("--out", default="var/accounts.txt", help="файл с паролями")
    args = parser.parse_args(argv)
    created = create_accounts(args.db)
    if created:
        write_accounts_file(args.out, created)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
