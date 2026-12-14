"""Задача 13: осмотр терминала с фото дефекта."""
import io
import re
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import create_app
from tools.accounts import create_accounts

ROOT = Path(__file__).resolve().parents[1]
NUMBER = "CSQU3054383"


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


def jpeg_bytes(size=(64, 48), exif_orientation=None):
    img = Image.new("RGB", size, (200, 30, 30))
    exif = Image.Exif()
    if exif_orientation is not None:
        exif[0x0112] = exif_orientation
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def setup_returned(tmp_path, key="t13"):
    """Чистый парк: прибытие, выдача, возврат. Клиент терминала готов к осмотру."""
    app, passwords, client = make_client(tmp_path)
    csrf_d = login(client, "dispatcher", passwords["dispatcher"])
    import_demo(client, csrf_d)
    client.post(
        f"/containers/{NUMBER}/events",
        data={
            "kind": "ARRIVED",
            "occurred_at": "2026-12-01T08:00",
            "csrf": csrf_d,
            "request_key": f"{key}-arrived",
            "location": "Терминал Север",
            "load": "empty",
            "condition": "ok",
        },
    )
    manager = TestClient(app)
    csrf_m = login(manager, "manager", passwords["manager"])
    for action, at, extra in (
        ("issue", "2026-12-01T09:00",
         {"tenant": "ООО «Демо»", "rate": "1500.00", "free_days": "2"}),
        ("return", "2026-12-05T10:00",
         {"location": "Терминал Север", "load": "empty"}),
    ):
        data = {
            "action": action,
            "occurred_at": at,
            "csrf": csrf_m,
            "request_key": f"{key}-{action}",
        }
        data.update(extra)
        response = manager.post(
            f"/containers/{NUMBER}/rent", data=data, follow_redirects=False
        )
        assert response.status_code == 303, response.text
    terminal = TestClient(app)
    csrf_t = login(terminal, "terminal", passwords["terminal"])
    return app, passwords, terminal, csrf_t


def post_inspection(client, csrf, key="t13-insp", at="2026-12-05T10:10",
                    description="вмятина двери", damaged="on", photo=None):
    data = {
        "csrf": csrf,
        "request_key": key,
        "occurred_at": at,
        "description": description,
    }
    if damaged is not None:
        data["damaged"] = damaged
    files = None
    if photo is not None:
        files = {"photo": photo}
    return client.post(
        f"/containers/{NUMBER}/inspection",
        data=data,
        files=files,
        follow_redirects=False,
    )


def db_rows(app, sql, params=()):
    conn = sqlite3.connect(str(app.state.config["db_path"]))
    conn.row_factory = sqlite3.Row
    rows = conn.execute(sql, params).fetchall()
    conn.close()
    return rows


def photo_files(app):
    photos_dir = app.state.config["photos_dir"]
    if not photos_dir.is_dir():
        return []
    return [p.name for p in photos_dir.iterdir()]


def test_form_has_capture_and_accept(tmp_path):
    """Форма терминала содержит accept=image/* и capture=environment."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    html = client.get(f"/containers/{NUMBER}/inspection").text
    assert 'accept="image/*"' in html
    assert 'capture="environment"' in html
    assert 'type="file"' in html


def test_real_jpeg_inspection_links_event_and_file(tmp_path):
    """Настоящий JPEG: EXIF-поворот, перекодировка без метаданных, связь."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    raw = jpeg_bytes(size=(48, 64), exif_orientation=6)
    response = post_inspection(
        client, csrf, photo=("defect.jpg", raw, "image/jpeg")
    )
    assert response.status_code == 303, response.text
    inspections = db_rows(
        app,
        "SELECT i.*, e.kind FROM inspections i"
        " JOIN events e ON e.id = i.event_id",
    )
    assert len(inspections) == 1
    row = dict(inspections[0])
    assert row["kind"] == "INSPECTED"
    assert row["description"] == "вмятина двери"
    stored = app.state.config["photos_dir"] / row["photo_key"]
    assert stored.is_file()
    # перекодировано без метаданных и повёрнуто по EXIF (6 -> 64x48)
    saved = Image.open(stored)
    assert saved.format == "JPEG"
    assert saved.size == (64, 48)
    assert not saved.getexif()
    # sha256 соответствует файлу
    import hashlib
    assert row["sha256"] == hashlib.sha256(stored.read_bytes()).hexdigest()
    # терминал и диспетчер видят файл
    served = client.get(f"/photos/{row['photo_key']}")
    assert served.status_code == 200
    dispatcher = TestClient(app)
    login(dispatcher, "dispatcher", passwords["dispatcher"])
    assert dispatcher.get(f"/photos/{row['photo_key']}").status_code == 200


def test_defect_without_description_or_photo_rejected(tmp_path):
    """Дефект без описания или фото не сохраняется."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    no_desc = post_inspection(
        client, csrf, key="no-desc", description="",
        photo=("defect.jpg", jpeg_bytes(), "image/jpeg"),
    )
    assert no_desc.status_code == 200
    assert "описание" in no_desc.text
    no_photo = post_inspection(client, csrf, key="no-photo", photo=None)
    assert no_photo.status_code == 200
    assert "фото" in no_photo.text
    assert db_rows(app, "SELECT * FROM inspections") == []
    assert db_rows(app, "SELECT * FROM events WHERE kind = 'INSPECTED'") == []
    assert photo_files(app) == []


def test_wrong_mime_rejected(tmp_path):
    """Заявленный неверный MIME отклоняется."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    response = post_inspection(
        client, csrf, photo=("notes.txt", b"plain text", "text/plain")
    )
    assert response.status_code == 200
    assert "JPEG или PNG" in response.text
    assert db_rows(app, "SELECT * FROM inspections") == []
    assert photo_files(app) == []


def test_spoofed_content_rejected(tmp_path):
    """MIME image/jpeg, но содержимое не изображение: Pillow отклоняет."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    response = post_inspection(
        client, csrf, photo=("fake.jpg", b"this is not a jpeg", "image/jpeg")
    )
    assert response.status_code == 200
    assert "не является изображением" in response.text
    assert db_rows(app, "SELECT * FROM inspections") == []
    assert db_rows(app, "SELECT * FROM events WHERE kind = 'INSPECTED'") == []
    assert photo_files(app) == []


def test_heic_hint_suggests_jpeg(tmp_path):
    """Для HEIC подсказка сохранить как JPEG."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    response = post_inspection(
        client, csrf, photo=("defect.heic", b"data", "image/heic")
    )
    assert response.status_code == 200
    assert "HEIC" in response.text
    assert "JPEG" in response.text


def test_photo_access_forbidden_for_other_roles(tmp_path):
    """Менеджер и бухгалтер получают 403 на файл и форму осмотра."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    response = post_inspection(
        client, csrf, photo=("defect.jpg", jpeg_bytes(), "image/jpeg")
    )
    assert response.status_code == 303
    key = db_rows(app, "SELECT photo_key FROM inspections")[0]["photo_key"]
    for role in ("manager", "accountant"):
        other = TestClient(app)
        login(other, role, passwords[role])
        assert other.get(f"/photos/{key}").status_code == 403
        assert other.get(f"/containers/{NUMBER}/inspection").status_code == 403
        denied = other.post(
            f"/containers/{NUMBER}/inspection",
            data={
                "csrf": "x",
                "occurred_at": "2026-12-05T11:00",
                "description": "попытка",
            },
        )
        assert denied.status_code == 403
    # файл недоступен как публичная статика
    anon = TestClient(app)
    assert anon.get(f"/static/{key}").status_code == 404


def test_healthy_inspection_without_photo_is_listed(tmp_path):
    """Осмотр без дефекта и фото: запись в inspections и строка на странице."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    response = post_inspection(
        client, csrf, key="t13-healthy", description="без повреждений",
        damaged=None, photo=None,
    )
    assert response.status_code == 303, response.text
    rows = db_rows(app, "SELECT * FROM inspections")
    assert len(rows) == 1
    assert rows[0]["photo_key"] is None
    assert rows[0]["sha256"] is None
    page = client.get(f"/containers/{NUMBER}/inspection").text
    assert "без повреждений" in page
    assert photo_files(app) == []


def test_post_inspection_forbidden_for_dispatcher(tmp_path):
    """Записывать осмотр может только терминал."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    dispatcher = TestClient(app)
    csrf_d = login(dispatcher, "dispatcher", passwords["dispatcher"])
    response = dispatcher.post(
        f"/containers/{NUMBER}/inspection",
        data={
            "csrf": csrf_d,
            "occurred_at": "2026-12-05T10:10",
            "description": "вмятина",
            "damaged": "on",
        },
        files={"photo": ("d.jpg", jpeg_bytes(), "image/jpeg")},
    )
    assert response.status_code == 403
    assert db_rows(app, "SELECT * FROM inspections") == []


def test_own_file_cleaned_on_conflict(tmp_path):
    """При конфликте ключа собственный новый файл удаляется."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    first = post_inspection(
        client, csrf, key="dup", photo=("a.jpg", jpeg_bytes(), "image/jpeg")
    )
    assert first.status_code == 303
    before = photo_files(app)
    assert len(before) == 1
    conflict = post_inspection(
        client, csrf, key="dup", at="2026-12-05T10:20",
        description="другой дефект",
        photo=("b.jpg", jpeg_bytes(), "image/jpeg"),
    )
    assert conflict.status_code == 409
    assert photo_files(app) == before
    assert not any(name.startswith(".tmp-") for name in photo_files(app))
    assert db_rows(app, "SELECT * FROM inspections").__len__() == 1


def test_replay_does_not_duplicate_file(tmp_path):
    """Повтор формы с тем же ключом и телом: один файл и одна запись."""
    app, passwords, client, csrf = setup_returned(tmp_path)
    raw = jpeg_bytes()
    for _ in range(2):
        response = post_inspection(
            client, csrf, key="replay", photo=("a.jpg", raw, "image/jpeg")
        )
        assert response.status_code == 303
    assert len(db_rows(app, "SELECT * FROM inspections")) == 1
    assert len(photo_files(app)) == 1
