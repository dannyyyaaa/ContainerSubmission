"""Импорт событий из Excel: предпросмотр, подтверждение, идемпотентность."""
import io
import re
from pathlib import Path

import pytest
from openpyxl import Workbook

from app import imports
from test_24 import NUMBER, login, make_clients


def events_xlsx(rows):
    wb = Workbook()
    ws = wb.active
    ws.title = "События"
    ws.append(["Номер", "Событие", "Время", "Терминал", "Загрузка",
               "Состояние", "Рейс", "Причина"])
    for row in rows:
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


@pytest.fixture(scope="module")
def clients_set(tmp_path_factory):
    tmp_path = tmp_path_factory.mktemp("events-import")
    return make_clients(tmp_path, "events-import")


def upload(clients, csrf, data, profile="events"):
    page = clients["dispatcher"].post(
        "/imports/preview",
        data={"csrf": csrf["dispatcher"], "profile": profile},
        files={"file": ("events.xlsx", data, "application/octet-stream")},
    )
    assert page.status_code == 200, page.text
    match = re.search(r"импорта №(\d+)", page.text)
    assert match, page.text
    return int(match.group(1))


def test_parse_preview_rows():
    data = events_xlsx([
        [NUMBER, "Прибытие", "2026-12-01 08:00", "Терминал Север",
         "порожний", "исправен", "", ""],
        [NUMBER, "Назначение", "01.12.2026 09:00", "", "", "", "TR-204", ""],
        ["CSQU3054384", "Прибытие", "2026-12-01 08:00", "Терминал Север",
         "порожний", "исправен", "", ""],
        [NUMBER, "Полёт", "2026-12-01 08:00", "", "", "", "", ""],
        [NUMBER, "Прибытие", "не время", "Терминал Север", "порожний",
         "исправен", "", ""],
        [NUMBER, "Прибытие", "2026-12-01 08:00", "", "порожний",
         "исправен", "", ""],
    ])
    rows = imports.parse_events(data)
    assert [r.result for r in rows] == [
        "OK", "OK", "CHECK_DIGIT", "BAD_KIND", "BAD_TIME", "BAD_FIELD",
    ]
    assert rows[0].occurred_at == "2026-12-01T05:00:00Z"
    assert rows[0].payload == {
        "location": "Терминал Север", "load": "empty", "condition": "ok",
    }
    assert rows[1].payload == {"trip": "TR-204"}


def test_bad_header_rejected():
    wb = Workbook()
    ws = wb.active
    ws.append(["Номер", "Тип"])
    buf = io.BytesIO()
    wb.save(buf)
    with pytest.raises(imports.ImportError400):
        imports.parse_events(buf.getvalue())


def test_duplicate_in_file():
    row = [NUMBER, "Прибытие", "2026-12-01 08:00", "Терминал Север",
           "порожний", "исправен", "", ""]
    rows = imports.parse_events(events_xlsx([row, list(row)]))
    assert [r.result for r in rows] == ["OK", "DUPLICATE"]


def test_confirm_and_idempotency(clients_set):
    app, clients, csrf = clients_set
    data = events_xlsx([
        [NUMBER, "Прибытие", "2026-12-01 08:00", "Терминал Север",
         "порожний", "исправен", "", ""],
        [NUMBER, "Назначение", "2026-12-01 09:00", "", "", "", "TR-300", ""],
        ["ABCU0000017", "Прибытие", "2026-12-01 08:30", "Терминал Юг",
         "гружёный", "исправен", "", ""],
    ])
    import_id = upload(clients, csrf, data)
    page = clients["dispatcher"].post(
        f"/imports/{import_id}/confirm", data={"csrf": csrf["dispatcher"]},
        follow_redirects=False,
    )
    assert page.status_code == 303
    # три события записаны: по CSVU — прибытие и рейс, по ABCU — прибытие
    card = clients["dispatcher"].get(f"/containers/{NUMBER}").text
    assert "Терминал Север" in card
    assert "TR-300" in card
    card2 = clients["dispatcher"].get("/containers/ABCU0000017").text
    assert "Терминал Юг" in card2
    # повторное подтверждение не создаёт новых событий
    page = clients["dispatcher"].post(
        f"/imports/{import_id}/confirm", data={"csrf": csrf["dispatcher"]},
    ).text
    assert "Записано событий: 0" in page
    history = clients["dispatcher"].get(f"/containers/{NUMBER}").text
    assert history.count('data-kind="ASSIGNED"') == 1  # событие не задвоено


def test_unknown_container_marked(clients_set):
    app, clients, csrf = clients_set
    from app import iso
    missing = "TEMU765432"
    number = missing + str(iso.expected_check_digit(missing))
    import_id = upload(clients, csrf, events_xlsx([
        [number, "Прибытие", "2026-12-02 08:00", "Терминал Север",
         "порожний", "исправен", "", ""],
    ]))
    clients["dispatcher"].post(
        f"/imports/{import_id}/confirm", data={"csrf": csrf["dispatcher"]},
    )
    page = clients["dispatcher"].get(f"/imports/{import_id}").text
    assert "Нет в реестре" in page


def test_roles_and_sample(clients_set):
    app, clients, csrf = clients_set
    denied = clients["manager"].post(
        "/imports/preview",
        data={"csrf": csrf["manager"], "profile": "events"},
        files={"file": ("e.xlsx", events_xlsx([]), "application/octet-stream")},
    )
    assert denied.status_code == 403
    sample = clients["dispatcher"].get("/import/example-events")
    assert sample.status_code == 200
    rows = imports.parse_events(sample.content)
    assert any(r.result == "OK" for r in rows)
    assert any(r.result == "DUPLICATE" for r in rows)
    page = clients["dispatcher"].get("/import").text
    assert "События из Excel" in page
