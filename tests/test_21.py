"""Задача 21: проверка README, pitch, команд, ссылок и примеров API."""
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import billing, db, events, imports
from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
README_PATH = ROOT / "README.md"
PITCH_PATH = ROOT / "docs" / "pitch.md"
JURY_GUIDE_PATH = ROOT / "docs" / "jury_guide.md"
PRESENTATION_PATH = ROOT / "docs" / "presentation.html"
FRESH_PATH = ROOT / "docs" / "fresh.md"
EVAL_PATH = ROOT / "docs" / "eval.md"
README = README_PATH.read_text(encoding="utf-8")
PITCH = PITCH_PATH.read_text(encoding="utf-8")
JURY_GUIDE = JURY_GUIDE_PATH.read_text(encoding="utf-8")
PRESENTATION = PRESENTATION_PATH.read_text(encoding="utf-8")


@pytest.fixture(scope="module", autouse=True)
def synthetic_fixtures():
    subprocess.run(
        [sys.executable, "-m", "tools.sample"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )


def markdown_targets(document: Path):
    text = document.read_text(encoding="utf-8")
    for match in re.finditer(r"\[[^\]]+\]\(([^)]+)\)", text):
        target = match.group(1).strip().split("#", 1)[0]
        if not target or target.startswith(("http://", "https://", "mailto:")):
            continue
        yield document, target


def login(client: TestClient, role: str, password: str) -> str:
    response = client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )
    assert response.status_code == 303
    html = client.get("/").text
    return html.split('name="csrf" value="', 1)[1].split('"', 1)[0]


def seed_documented_charge(app):
    passwords = create_accounts(app.state.config["db_path"])
    conn = db.connect(app.state.config["db_path"])
    try:
        actor_id = conn.execute(
            "SELECT id FROM users WHERE login = 'manager'"
        ).fetchone()["id"]
        with db.operation(conn):
            container_id = conn.execute(
                "INSERT INTO containers (number, type, created_at) VALUES (?, ?, ?)",
                ("CSQU3054383", "40HC", "2026-11-30T00:00:00+00:00"),
            ).lastrowid
            events.append(
                conn, container_id, "ARRIVED", "2026-12-01T05:00:00Z", actor_id,
                {"location": "Терминал Север", "load": "empty", "condition": "ok"},
                request_key="doc-21-arrived",
            )
            issued = events.append(
                conn, container_id, "ISSUED", "2026-12-01T06:00:00Z", actor_id,
                {"tenant": "ООО «Демо»", "rate_kop": 150000, "free_days": 2},
                request_key="doc-21-issued",
            )
            returned = events.append(
                conn, container_id, "RETURNED", "2026-12-05T07:00:00Z", actor_id,
                {"location": "Терминал Север", "load": "empty"},
                request_key="doc-21-returned",
            )
            charge = billing.record_charge(conn, issued, returned)
            assert charge["id"] == 1
            assert charge["amount_kop"] == 450000
    finally:
        conn.close()
    return passwords


def unused_local_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_required_files_and_local_links():
    required = [
        "README.md", "docs/pitch.md", "docs/jury_guide.md",
        "docs/presentation.html", "docs/eval.md", "docs/fresh.md",
        "docs/offline.html", "app/main.py", "app/schema.sql",
        "fixtures/demo.xlsx", "fixtures/large.xlsx", "fixtures/expected.json",
        "fixtures/jury_expected.json", "requirements.lock", "tools/accounts.py",
        "tools/sample.py", "tools/jury.py", "tools/eval.py",
        "tests/test_19.py", "tests/test_21.py",
    ]
    for relative in required:
        assert (ROOT / relative).is_file(), relative
    checked = 0
    for document in (README_PATH, PITCH_PATH, JURY_GUIDE_PATH, FRESH_PATH, EVAL_PATH):
        for source, target in markdown_targets(document):
            path = (source.parent / target).resolve()
            path.relative_to(ROOT)
            assert path.is_file(), f"{source.relative_to(ROOT)} -> {target}"
            checked += 1
    assert checked >= 15


def test_readme_required_sections_and_commands():
    for heading in (
        "## Чистый старт в Windows", "## Вход и роли", "## Тесты и измерения",
        "## Повторяемое демо", "## Сетевое демо по локальной сети",
        "## Карта импорта", "## Архитектура и схема данных", "## Допущения",
        "## Ограничения", "## Сохранение и восстановление",
    ):
        assert heading in README
    commands = [
        "py -m venv .venv",
        r".\.venv\Scripts\python.exe -m pip install -r requirements.lock",
        r".\.venv\Scripts\python.exe -m tools.accounts",
        r".\.venv\Scripts\python.exe -m tools.sample",
        r".\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000",
        r".\.venv\Scripts\python.exe -m pytest -q tests/test_21.py",
        r".\.venv\Scripts\python.exe -m pytest -q",
        r".\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000",
    ]
    for command in commands:
        assert command in README
    start = [README.index(command) for command in commands[:5]]
    assert start == sorted(start)
    for phrase in ("ipconfig", "Ctrl+C", "Copy-Item", "$env:APP_DATA_DIR"):
        assert phrase in README


def test_import_map_matches_implementation():
    assert f"{imports.MAX_FILE_BYTES // 1024 // 1024} МиБ" in README
    assert f"{imports.MAX_UNCOMPRESSED_BYTES // 1024 // 1024} МиБ" in README
    assert f"{imports.MAX_ROWS:,}".replace(",", " ") in README
    assert f"{imports.MAX_COLS} колонок" in README
    assert f"{imports.BOOK_MAX_COLS} колонок" in README
    assert f"{imports.PAGE_SIZE} карточек" in README
    for sheet in imports.BOOK_SHEETS:
        assert f"`{sheet}`" in README
    folded_readme = README.casefold()
    for headers in imports.BOOK_HEADERS.values():
        for title in headers.values():
            assert title.casefold() in folded_readme


def test_documented_photo_generator_runs(tmp_path):
    match = re.search(
        r'^\.\\\.venv\\Scripts\\python\.exe -c "([^"]+)"$', README, re.MULTILINE
    )
    assert match is not None
    (tmp_path / "var").mkdir()
    subprocess.run(
        [sys.executable, "-c", match.group(1)],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    with Image.open(tmp_path / "var" / "defect.jpg") as image:
        assert image.format == "JPEG"
        assert image.size == (320, 240)


def test_accounts_command_and_real_uvicorn_health(tmp_path):
    data_dir = tmp_path / "network-demo"
    db_path = data_dir / "demo.db"
    accounts_path = data_dir / "accounts.txt"
    created = subprocess.run(
        [
            sys.executable, "-m", "tools.accounts", "--db", str(db_path),
            "--out", str(accounts_path),
        ],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    assert created.stdout == ""
    assert created.stderr == ""
    assert accounts_path.is_file()
    conn = sqlite3.connect(str(db_path))
    try:
        roles = {row[0] for row in conn.execute("SELECT role FROM users")}
    finally:
        conn.close()
    assert roles == {"dispatcher", "manager", "terminal", "accountant"}

    port = unused_local_port()
    env = os.environ.copy()
    env["APP_ENV"] = "test"
    env["APP_DATA_DIR"] = str(data_dir)
    process = subprocess.Popen(
        [
            sys.executable, "-m", "uvicorn", "app.main:app",
            "--host", "127.0.0.1", "--port", str(port),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        deadline = time.monotonic() + 20
        response = None
        while time.monotonic() < deadline:
            assert process.poll() is None, "Uvicorn завершился до проверки /health"
            try:
                response = httpx.get(
                    f"http://127.0.0.1:{port}/health", timeout=0.3
                )
                break
            except httpx.HTTPError:
                time.sleep(0.1)
        assert response is not None, "Uvicorn не открыл /health за 20 секунд"
        assert response.status_code == 200
        assert response.json() == {"ok": True}
        login_page = httpx.get(f"http://127.0.0.1:{port}/login", timeout=2)
        assert login_page.status_code == 200
        assert 'name="login"' in login_page.text
        assert 'name="password"' in login_page.text
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
        if process.stdout is not None:
            process.stdout.close()


def test_documented_fresh_api_examples(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "api"})
    passwords = seed_documented_charge(app)
    client = TestClient(app)
    csrf = login(client, "accountant", passwords["accountant"])
    text = FRESH_PATH.read_text(encoding="utf-8")
    http_examples = re.findall(r"```http\n(.*?)```", text, re.DOTALL)
    json_examples = re.findall(r"```json\n(.*?)```", text, re.DOTALL)
    assert len(http_examples) == 2
    assert len(json_examples) == 2

    post_example = http_examples[0]
    path = re.search(r"^POST (\S+) HTTP/1\.1", post_example).group(1)
    key = re.search(r"^Idempotency-Key: (\S+)", post_example, re.MULTILINE).group(1)
    body = json.loads(post_example.split("\n\n", 1)[1])
    headers = {"Idempotency-Key": key, "X-CSRF-Token": csrf}
    created = client.post(path, json=body, headers=headers)
    assert created.status_code == 201, created.text
    assert created.json() == json.loads(json_examples[0])
    repeated = client.post(path, json=body, headers=headers)
    assert repeated.status_code == 200
    assert repeated.json() == {
        "number": created.json()["number"],
        "status": created.json()["status"],
    }

    get_path = re.search(r"^GET (\S+) HTTP/1\.1", http_examples[1]).group(1)
    status = client.get(get_path)
    assert status.status_code == 200
    assert status.json() == json.loads(json_examples[1])
    assert client.get("/mock/fresh/invoices/DEMO-9999").status_code == 404


def test_pitch_has_timed_script_and_seven_questions():
    for heading in (
        "## 20 секунд — боль", "## 90 секунд — демо",
        "## 40 секунд — как устроено и цифры", "## 30 секунд — итоги",
    ):
        assert heading in PITCH
    numbers = re.findall(r"^### Вопрос (\d+)\.", PITCH, re.MULTILINE)
    assert numbers == [str(number) for number in range(1, 8)]
    assert "## 7 вероятных вопросов жюри" in PITCH


def test_pitch_metrics_match_eval_report():
    report = EVAL_PATH.read_text(encoding="utf-8")
    rows = re.findall(
        r"^\| (?:Система \(ISO \+ дубли\)|Простой regex) \| "
        r"([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \| ([^|]+) \|$",
        report,
        re.MULTILINE,
    )
    assert len(rows) == 4
    for row in rows:
        # Время прогона недетерминировано и в pitch не сравнивается.
        deterministic = [value.strip() for value in row[:-1]]
        for value in deterministic:
            assert value in PITCH
    for statement in (
        "синтетических наборах", "Токены приложения неприменимы",
        "LLM", "живая интеграция", "только кандидатов",
    ):
        assert statement.lower() in PITCH.lower()


def test_offline_result_labels_are_russian():
    html = (ROOT / "docs" / "offline.html").read_text(encoding="utf-8")
    table = html.split("<h2>Шаг 1.", 1)[1].split("</tbody>", 1)[0]
    header = table.split("<thead>", 1)[1].split("</thead>", 1)[0]
    titles = re.findall(r"<th>(.*?)</th>", header)
    column = titles.index("Результат")
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table.split("</thead>", 1)[1], re.DOTALL):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL)
        if len(cells) <= column or "colspan" in row:
            continue
        label = re.sub(r"<[^>]+>", "", cells[column]).strip()
        assert label, row
        assert not re.search(r"[A-Za-z]", label), label
    assert "Дубликат" in html
    assert "DUPLICATE" not in html


def test_inspection_without_damage_shows_clean_text(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "insp"})
    passwords = create_accounts(app.state.config["db_path"])
    conn = db.connect(app.state.config["db_path"])
    try:
        with db.operation(conn):
            conn.execute(
                "INSERT INTO containers (number, type, created_at) VALUES (?, ?, ?)",
                ("CSQU3054383", "40HC", "2026-12-01T00:00:00+00:00"),
            )
    finally:
        conn.close()
    client = TestClient(app)
    csrf = login(client, "terminal", passwords["terminal"])
    created = client.post(
        "/containers/CSQU3054383/inspection",
        data={
            "csrf": csrf,
            "request_key": "t21-insp-clean",
            "occurred_at": "2026-12-02T10:00",
            "description": "",
        },
        follow_redirects=False,
    )
    assert created.status_code == 303, created.text
    page = client.get("/containers/CSQU3054383/inspection")
    assert page.status_code == 200
    assert "Без повреждений" in page.text


def test_jury_guide_contains_checked_demo_expectations():
    for phrase in (
        "fixtures/demo.xlsx", "fixtures/jury.xlsx",
        "8 OK / 1 CHECK_DIGIT / 1 DUPLICATE",
        "30 OK / 1 CHECK_DIGIT / 1 DUPLICATE",
        "4500 руб.", "3200 руб.", "DEMO-0001", "f2fcdd9",
        "APP_ALLOWED_HOSTS", "APP_ALLOWED_ORIGINS", "APP_COOKIE_SECURE",
        r".\.venv\Scripts\python.exe -m tools.jury",
    ):
        assert phrase in JURY_GUIDE


def test_presentation_is_self_contained_and_has_all_slides():
    assert PRESENTATION.lstrip().startswith("<!DOCTYPE html>")
    assert '<html lang="ru">' in PRESENTATION
    assert not re.search(r"https?://", PRESENTATION, re.IGNORECASE)
    assert not re.search(r"@import|url\s*\(\s*['\"]?\s*(?:https?:)?//", PRESENTATION, re.IGNORECASE)
    assert not re.search(r"\b(?:src|href)\s*=\s*['\"]\s*(?:https?:)?//", PRESENTATION, re.IGNORECASE)
    slide_ids = re.findall(r'<section class="slide[^"]*" id="slide-(\d+)"', PRESENTATION)
    assert slide_ids == [str(number) for number in range(1, 13)]
    for title in (
        "Проблема и архитектура", "Импорт и валидация", "Роль: Диспетчер",
        "Роль: Менеджер", "Роль: Сотрудник терминала", "Роль: Бухгалтер",
        "Сводка, as_of и таймлайн", "Безопасность и надёжность",
        "Результаты и цифры качества", "Живое демо и запуск",
        "Ограничения и развитие",
    ):
        assert f'data-title="{title}"' in PRESENTATION
    for control in ("prev-slide", "next-slide", "print-deck"):
        assert f'id="{control}"' in PRESENTATION
    for key in ('"ArrowRight"', '"ArrowLeft"', '"Home"', '"End"'):
        assert key in PRESENTATION
    assert "window.print()" in PRESENTATION
    assert "@media print" in PRESENTATION
    assert "@page" in PRESENTATION
    for fact in (
        "318", "100%", "80%", "CSQU3054383", "4500 руб.", "3200 руб.",
        "DEMO-0001", "PostgreSQL", "Service Worker",
    ):
        assert fact in PRESENTATION
