"""Задача 20б: русские тексты отказов — причина, следующий шаг, ссылка,
без сырых кодов в HTML. Прежние коды и статусы не меняются."""
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import messages
from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"

# Сырые коды и внутренние термины, запрещённые в пользовательском HTML.
RAW_TOKENS = (
    "EventError", "KeyConflictError", "LateEventError", "RepairError",
    "Traceback", "payload_json", "ImportError400",
)


@pytest.fixture(scope="module", autouse=True)
def fixtures_ready():
    subprocess.run([sys.executable, str(ROOT / "tools" / "sample.py")], check=True)


def make_client(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    return app, passwords, TestClient(app)


def login(client, role, password):
    client.post(
        "/login",
        data={"login": role, "password": password},
        follow_redirects=False,
    )
    html = client.get("/").text
    marker = 'name="csrf" value="'
    return html.split(marker, 1)[1].split('"', 1)[0]


def import_demo(client, csrf):
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    html = client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    import_id = int(re.search(r"импорта №(\d+)", html).group(1))
    client.post(f"/imports/{import_id}/confirm", data={"csrf": csrf})


def post_event(client, kind, at, csrf, key, **fields):
    data = {
        "kind": kind, "occurred_at": at, "csrf": csrf, "request_key": key,
    }
    data.update(fields)
    return client.post(
        f"/containers/{NUMBER}/events", data=data, follow_redirects=False
    )


def post_rent(client, action, at, csrf, key, **fields):
    data = {"action": action, "occurred_at": at, "csrf": csrf, "request_key": key}
    data.update(fields)
    return client.post(
        f"/containers/{NUMBER}/rent", data=data, follow_redirects=False
    )


def post_repair(client, action, at, csrf, key, **fields):
    data = {"action": action, "occurred_at": at, "csrf": csrf, "request_key": key}
    data.update(fields)
    return client.post(
        f"/containers/{NUMBER}/repair", data=data, follow_redirects=False
    )


def jpeg_bytes():
    from PIL import Image
    import io
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (200, 30, 30)).save(buf, format="JPEG")
    return buf.getvalue()


def post_inspection(client, at, csrf, key, damaged="on"):
    files = None
    if damaged is not None:
        files = {"photo": ("defect.jpg", jpeg_bytes(), "image/jpeg")}
    return client.post(
        f"/containers/{NUMBER}/inspection",
        data={
            "occurred_at": at, "csrf": csrf, "request_key": key,
            "description": "вмятина двери", "damaged": damaged,
        },
        files=files,
        follow_redirects=False,
    )


def setup(tmp_path, role):
    """Чистое приложение, импорт демо, вход нужной роли."""
    app, passwords, client = make_client(tmp_path)
    csrf_d = login(client, "dispatcher", passwords["dispatcher"])
    import_demo(client, csrf_d)
    if role == "dispatcher":
        return app, passwords, client, csrf_d
    other = TestClient(app)
    csrf = login(other, role, passwords[role])
    return app, passwords, other, csrf


def arrived(client, csrf, at="2026-12-01T08:00", key="arr-1"):
    return post_event(
        client, "ARRIVED", at, csrf, key,
        location="Терминал Север", load="empty", condition="ok",
    )


def issue(client, csrf, key="iss-1", at="2026-12-01T09:00"):
    return post_rent(
        client, "issue", at, csrf, key,
        tenant="ООО «Демо»", rate="1500.00", free_days="2",
    )


def assert_refusal(html, *reason_words):
    """Причина и следующий шаг на русском, сырых кодов нет."""
    assert 'class="error"' in html
    assert 'role="alert"' in html
    assert "Причина:" in html
    assert "Что сделать сначала:" in html
    for word in reason_words:
        assert word in html
    for token in RAW_TOKENS:
        assert token not in html


# 1. Ремонт без осмотра с повреждением.
def test_repair_without_damaged_inspection(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "terminal")
    response = post_repair(
        client, "start", "2026-12-01T10:00", csrf, "r-no-insp",
        contractor="ДемоСервис",
    )
    assert response.status_code == 200
    assert_refusal(response.text, "осмотр", "не повреждён")
    assert f'href="/containers/{NUMBER}/inspection"' in response.text


# 2а. Выдача повреждённого контейнера.
def test_issue_damaged_rejected(tmp_path):
    app, passwords, client, csrf_t = setup(tmp_path, "terminal")
    dispatcher = TestClient(app)
    csrf_d = login(dispatcher, "dispatcher", passwords["dispatcher"])
    assert arrived(dispatcher, csrf_d).status_code == 303
    assert post_inspection(client, "2026-12-01T08:30", csrf_t, "insp-d").status_code == 303
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    response = issue(manager, csrf_m)
    assert response.status_code == 200
    assert_refusal(response.text, "поврежд", "ремонт")


# 2б. Выдача контейнера в ремонте.
def test_issue_in_repair_rejected(tmp_path):
    app, passwords, client, csrf_t = setup(tmp_path, "terminal")
    dispatcher = TestClient(app)
    csrf_d = login(dispatcher, "dispatcher", passwords["dispatcher"])
    assert arrived(dispatcher, csrf_d).status_code == 303
    assert post_inspection(client, "2026-12-01T08:30", csrf_t, "insp-r").status_code == 303
    assert post_repair(
        client, "start", "2026-12-01T08:40", csrf_t, "r-start",
        contractor="ДемоСервис",
    ).status_code == 303
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    response = issue(manager, csrf_m)
    assert response.status_code == 200
    assert_refusal(response.text, "поврежд", "ремонт")


# 3. Ремонт контейнера в аренде.
def test_repair_during_rent_rejected(tmp_path):
    app, passwords, client, csrf_t = setup(tmp_path, "terminal")
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    assert issue(manager, csrf_m).status_code == 303
    assert post_inspection(client, "2026-12-02T10:00", csrf_t, "insp-rent").status_code == 303
    response = post_repair(
        client, "start", "2026-12-02T10:10", csrf_t, "r-rent",
        contractor="ДемоСервис",
    )
    assert response.status_code == 200
    assert_refusal(response.text, "аренд", "возврат")


# 4. Возврат без выдачи.
def test_return_without_issue_rejected(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "manager")
    response = post_rent(
        client, "return", "2026-12-05T10:00", csrf, "ret-no-issue",
        location="Терминал Север", load="empty",
    )
    assert response.status_code == 200
    assert_refusal(response.text, "возврат без выдачи", "Выдать в аренду")


# 5. Вторая открытая аренда.
def test_second_open_rent_rejected(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "manager")
    assert issue(client, csrf).status_code == 303
    response = issue(client, csrf, key="iss-2", at="2026-12-02T09:00")
    assert response.status_code == 200
    assert_refusal(response.text, "вторая открытая аренда", "возврат")


# 6. Двойное назначение на рейс.
def test_double_assignment_rejected(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "dispatcher")
    assert arrived(client, csrf).status_code == 303
    assert post_event(
        client, "ASSIGNED", "2026-12-01T08:10", csrf, "asg-1", trip="TR-204"
    ).status_code == 303
    response = post_event(
        client, "ASSIGNED", "2026-12-01T08:20", csrf, "asg-2", trip="TR-205"
    )
    assert response.status_code == 200
    assert_refusal(response.text, "двойное назначение", "Снять назначение")


# 7. Завершение ремонта без начала.
def test_finish_without_start_rejected(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "terminal")
    response = post_repair(
        client, "finish", "2026-12-01T11:00", csrf, "fin-no-start",
        cost="3200.00",
    )
    assert response.status_code == 200
    assert_refusal(response.text, "нет открытого ремонта", "начните ремонт")


# 8. Поздняя запись до последнего события.
def test_late_event_rejected(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "dispatcher")
    assert arrived(client, csrf).status_code == 303
    response = post_event(
        client, "LOAD_SET", "2026-11-30T08:00", csrf, "late-1", load="laden"
    )
    assert response.status_code == 200
    assert_refusal(response.text, "поздний ввод", "не раньше последнего")


# 9. Действие не своей роли: названа нужная роль и к кому обратиться.
def test_foreign_role_rejected(tmp_path):
    app, passwords, client, csrf = setup(tmp_path, "dispatcher")
    response = post_rent(
        client, "issue", "2026-12-01T09:00", csrf, "role-issue",
        tenant="ООО «Демо»", rate="100", free_days="0",
    )
    assert response.status_code == 403
    html = response.text
    assert "менеджер" in html
    assert "manager" in html
    assert "Обратитесь" in html
    for token in RAW_TOKENS:
        assert token not in html


# 10. Неверная контрольная цифра ISO: названа ожидаемая цифра.
def test_check_digit_shows_expected(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "dispatcher")
    data = (ROOT / "fixtures" / "demo.xlsx").read_bytes()
    html = client.post(
        "/imports/preview",
        data={"csrf": csrf},
        files={"file": ("demo.xlsx", data, "application/octet-stream")},
    ).text
    assert "Неверная контрольная цифра" in html
    assert "ожидалась цифра 3" in html
    assert "исходном файле" in html  # следующий шаг


# 11. Повторный ключ с другим телом.
def test_duplicate_key_rejected(tmp_path):
    _app, _pw, client, csrf = setup(tmp_path, "dispatcher")
    first = post_event(
        client, "ASSIGNED", "2026-12-01T08:10", csrf, "dup-key", trip="TR-204"
    )
    # ARRIVED ещё не было — но для ключа важен конфликт тела, а не переход
    assert first.status_code in (200, 303)
    conflict = post_event(
        client, "ASSIGNED", "2026-12-01T08:10", csrf, "dup-key", trip="TR-999"
    )
    assert conflict.status_code == 409
    assert_refusal(conflict.text, "повторн", "Обновите страницу")
    assert f'href="/containers/{NUMBER}"' in conflict.text


# 12. Статусы и загрузка словами из задания.
def test_status_and_load_words(tmp_path):
    app, passwords, client, csrf = setup(tmp_path, "dispatcher")
    assert arrived(client, csrf).status_code == 303
    card = client.get(f"/containers/{NUMBER}").text
    assert "Статус: Простаивает" in card
    assert "Загрузка: Порожний" in card
    assert post_event(
        client, "LOAD_SET", "2026-12-01T08:05", csrf, "ld-1", load="laden"
    ).status_code == 303
    card = client.get(f"/containers/{NUMBER}").text
    assert "Загрузка: Гружёный" in card
    board = client.get("/", params={"q": NUMBER}).text
    assert "Простаивает" in board
    # «В ремонте» после осмотра и старта ремонта
    terminal = TestClient(app)
    csrf_t = login(terminal, "terminal", passwords["terminal"])
    assert post_inspection(terminal, "2026-12-01T09:00", csrf_t, "insp-w").status_code == 303
    assert post_repair(
        terminal, "start", "2026-12-01T09:10", csrf_t, "r-word",
        contractor="ДемоСервис",
    ).status_code == 303
    card = client.get(f"/containers/{NUMBER}").text
    assert "Статус: В ремонте" in card


def test_messages_unit():
    """Модуль сам по себе: все обязательные случаи дают причину и шаг."""
    cases = [
        "ремонт без повреждения запрещён",
        "выдача повреждённого запрещена",
        "выдача в ремонте запрещена",
        "ремонт в аренде запрещён",
        "возврат без выдачи",
        "вторая открытая аренда запрещена",
        "двойное назначение запрещено",
        "завершение без начала ремонта",
        "время 2026-11-30T07:00:00Z раньше последнего события"
        " 2026-12-05T07:00:00Z: поздний ввод",
        "ключ уже использован с другим телом события",
    ]
    for text in cases:
        refusal = messages.refusal_from_error(text, number=NUMBER)
        assert refusal.reason and refusal.next_step
        for token in RAW_TOKENS:
            assert token not in refusal.reason
            assert token not in refusal.next_step
    assert "3" in messages.check_digit_reason(3)
