import hashlib
import hmac
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SESSION_COOKIE = "session"
SESSION_TTL = timedelta(hours=12)

TIME_FMT = "%Y-%m-%dT%H:%M:%S+00:00"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    dk = hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P
    )
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        scheme, n, r, p, salt_hex, hash_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        dk = hashlib.scrypt(
            password.encode("utf-8"),
            salt=bytes.fromhex(salt_hex),
            n=int(n),
            r=int(r),
            p=int(p),
        )
        return hmac.compare_digest(dk.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int) -> tuple[str, str]:
    token = secrets.token_urlsafe(32)
    csrf = secrets.token_urlsafe(32)
    expires = (utcnow() + SESSION_TTL).strftime(TIME_FMT)
    conn.execute(
        "INSERT INTO sessions (token_hash, user_id, expires_at, csrf) VALUES (?, ?, ?, ?)",
        (hash_token(token), user_id, expires, csrf),
    )
    return token, csrf


def get_session_user(conn: sqlite3.Connection, token: str):
    row = conn.execute(
        """
        SELECT u.id, u.login, u.role, s.id AS session_id, s.csrf, s.expires_at
        FROM sessions s JOIN users u ON u.id = s.user_id
        WHERE s.token_hash = ?
        """,
        (hash_token(token),),
    ).fetchone()
    if row is None:
        return None
    if row["expires_at"] < utcnow().strftime(TIME_FMT):
        return None
    return row


def delete_session(conn: sqlite3.Connection, session_id: int) -> None:
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def check_csrf(session, token: str | None) -> bool:
    if not token:
        return False
    return hmac.compare_digest(
        session["csrf"].encode("utf-8"), token.encode("utf-8")
    )
