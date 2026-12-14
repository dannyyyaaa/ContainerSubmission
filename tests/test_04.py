import sqlite3

from fastapi.testclient import TestClient

from app import auth, db
from app.main import create_app
from tools.accounts import ROLES, create_accounts, main as accounts_main


def make_app(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    return app, passwords


def login(client, role, password):
    return client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )


def get_csrf(client):
    html = client.get("/").text
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def test_accounts_created_with_scrypt(tmp_path):
    app, passwords = make_app(tmp_path)
    assert set(passwords) == set(ROLES)
    assert len(set(passwords.values())) == len(ROLES)
    conn = db.connect(app.state.config["db_path"])
    rows = conn.execute("SELECT login, password_hash, role FROM users").fetchall()
    conn.close()
    assert len(rows) == len(ROLES)
    for row in rows:
        assert row["password_hash"].startswith("scrypt$")
        assert row["password_hash"] != passwords[row["login"]]
        assert auth.verify_password(passwords[row["login"]], row["password_hash"])
        assert not auth.verify_password("неверный", row["password_hash"])


def test_accounts_passwords_only_in_file(tmp_path, capsys):
    db_path = tmp_path / "data" / "demo.db"
    out = tmp_path / "var" / "accounts.txt"
    assert accounts_main(["--db", str(db_path), "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    text = out.read_text(encoding="utf-8")
    conn = sqlite3.connect(str(db_path))
    logins = [r[0] for r in conn.execute("SELECT login FROM users")]
    conn.close()
    assert set(logins) == set(ROLES)
    for role in ROLES:
        assert role in text
    # пароли не выводятся в консоль
    for line in text.splitlines():
        if ": " in line:
            assert line.split(": ", 1)[1] not in printed


def test_accounts_idempotent(tmp_path):
    app, passwords = make_app(tmp_path)
    again = create_accounts(app.state.config["db_path"])
    assert again == {}


def test_anonymous_board_closed(tmp_path):
    app, _passwords = make_app(tmp_path)
    client = TestClient(app)
    response = client.get("/", follow_redirects=False)
    assert response.status_code == 303
    assert response.headers["location"] == "/login"


def test_login_wrong_password(tmp_path):
    _app, _passwords = make_app(tmp_path)
    client = TestClient(_app)
    response = login(client, "dispatcher", "неверный")
    assert response.status_code == 403


def test_login_sets_cookie(tmp_path):
    _app, passwords = make_app(tmp_path)
    client = TestClient(_app)
    response = login(client, "dispatcher", passwords["dispatcher"])
    assert response.status_code == 303
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie
    assert "samesite=lax" in cookie.lower()
    assert client.get("/").status_code == 200


def test_foreign_role_forbidden(tmp_path):
    app, passwords = make_app(tmp_path)
    client = TestClient(app)
    login(client, "manager", passwords["manager"])
    response = client.get("/import")
    assert response.status_code == 403


def test_wrong_csrf_rejected(tmp_path):
    app, passwords = make_app(tmp_path)
    client = TestClient(app)
    login(client, "dispatcher", passwords["dispatcher"])
    response = client.post("/logout", data={"csrf": "поддельный"})
    assert response.status_code == 403
    assert client.get("/").status_code == 200


def test_logout_closes_access(tmp_path):
    app, passwords = make_app(tmp_path)
    client = TestClient(app)
    login(client, "dispatcher", passwords["dispatcher"])
    csrf = get_csrf(client)
    response = client.post(
        "/logout", data={"csrf": csrf}, follow_redirects=False
    )
    assert response.status_code == 303
    board = client.get("/", follow_redirects=False)
    assert board.status_code == 303
    assert board.headers["location"] == "/login"
