"""Формы событий отправляются с пустой причиной (поле необязательное)."""
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def test_event_without_reason_accepted(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": "dispatcher", "password": passwords["dispatcher"]},
        follow_redirects=False,
    )
    html = client.get("/").text
    csrf = html.split('name="csrf" value="', 1)[1].split('"', 1)[0]

    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    html = client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))
    client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})

    # поле reason не передаём вовсе — форма должна отправиться
    r = client.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED",
            "occurred_at": "2026-12-01T08:00",
            "csrf": csrf,
            "request_key": "test-no-reason",
            "location": "Терминал Север",
            "load": "empty",
            "condition": "ok",
        },
        follow_redirects=False,
    )
    assert r.status_code == 303

    db = sqlite3.connect(app.state.config["db_path"])
    row = db.execute(
        "SELECT reason FROM events WHERE request_key = ?", ("test-no-reason",)
    ).fetchone()
    db.close()
    assert row is not None
    assert row[0] in (None, "")

    # в карточке поле причины свёрнуто в details
    card = client.get(f"/containers/{NUMBER}").text
    assert "<summary>Добавить причину</summary>" in card
    assert "Причина (необязательно)" in card
