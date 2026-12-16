"""Новые функции после аудита: документы, экспорт, UX и предпросмотр."""
import io
import re
from pathlib import Path

import pytest
from openpyxl import load_workbook

from app import events, exports, workflow
from test_14 import setup_damaged, start_ok
from test_24 import NUMBER, make_clients, run_chronology


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    app, clients, csrf = make_clients(tmp_path_factory.mktemp("features"), "t35")
    run_chronology(clients, csrf, "t35")
    return app, clients, csrf


def workbook_from(response):
    workbook = load_workbook(io.BytesIO(response.content), read_only=True)
    try:
        return workbook.sheetnames, {
            title: list(workbook[title].values) for title in workbook.sheetnames
        }
    finally:
        workbook.close()


def test_printable_documents_are_real_operation_results(scenario):
    _app, clients, _csrf = scenario
    for doc_key, heading in (
        ("charge:1:act", "Акт аренды"),
        ("charge:1:invoice", "Счёт"),
        ("repair:1:act", "Акт выполненных работ"),
    ):
        response = clients["manager"].get(f"/documents/{doc_key}")
        assert response.status_code == 200, response.text
        assert heading in response.text
        assert "Печать / сохранить в PDF" in response.text
        assert "document-paper" in response.text
        assert NUMBER in response.text
        assert clients["dispatcher"].get(f"/documents/{doc_key}").status_code == 403
    invoice = clients["manager"].get("/documents/charge:1:invoice").text
    assert "4 500,00" in invoice and "появится после отправки" in invoice
    repair = clients["manager"].get("/documents/repair:1:act").text
    assert "3 200,00" in repair and "вмятина двери" in repair
    assert clients["manager"].get("/documents/unknown").status_code == 404


def test_document_registry_has_container_filter_and_direct_links(scenario):
    _app, clients, _csrf = scenario
    card = clients["manager"].get(f"/containers/{NUMBER}").text
    assert "/documents/charge:1:act" in card
    assert f"/documents?container={NUMBER}" in card
    registry = clients["manager"].get("/documents", params={"container": NUMBER}).text
    assert "Показаны документы контейнера" in registry
    assert registry.count('data-label="Тип"') == 3
    assert 'class="documents-table mobile-cards"' in registry


def test_registry_export_honours_filters_in_csv_and_xlsx(scenario):
    _app, clients, _csrf = scenario
    params = {"q": "CSQU", "format": "csv"}
    response = clients["dispatcher"].get("/export/registry", params=params)
    assert response.status_code == 200
    assert response.headers["content-disposition"] == 'attachment; filename="containers.csv"'
    text = response.content.decode("utf-8-sig")
    assert NUMBER in text and "ABCU" not in text
    assert "4 500,00" not in text and "450000" not in text
    response = clients["dispatcher"].get(
        "/export/registry", params={"q": "CSQU", "format": "xlsx"}
    )
    sheets, values = workbook_from(response)
    assert sheets == ["Контейнеры"]
    assert values["Контейнеры"][1][0] == NUMBER
    assert len(values["Контейнеры"]) == 2
    assert clients["dispatcher"].get(
        "/export/registry", params={"format": "pdf"}
    ).status_code == 400


def test_summary_export_contains_finances_only_for_allowed_roles(scenario):
    _app, clients, _csrf = scenario
    params = {
        "as_of": "2026-12-06T00:00", "period_from": "2026-12-01",
        "period_to": "2026-12-31", "format": "xlsx",
    }
    response = clients["accountant"].get("/export/summary", params=params)
    sheets, values = workbook_from(response)
    assert sheets == ["Состояние парка", "Затраты на ремонт"]
    assert any(NUMBER in row for row in values["Состояние парка"][1:])
    assert values["Затраты на ремонт"][1][-1] == "3 200,00"
    accountant_csv = clients["accountant"].get(
        "/export/summary", params={**params, "format": "csv"}
    )
    assert "3 200,00" in accountant_csv.content.decode("utf-8-sig")
    response = clients["dispatcher"].get("/export/summary", params=params)
    sheets, values = workbook_from(response)
    assert sheets == ["Состояние парка"]
    assert "3 200,00" not in str(values)
    csv_response = clients["dispatcher"].get(
        "/export/summary", params={**params, "format": "csv"}
    )
    assert NUMBER in csv_response.content.decode("utf-8-sig")


def test_export_helpers_reject_unknown_format():
    with pytest.raises(ValueError):
        exports.registry_export([], "pdf")
    with pytest.raises(ValueError):
        exports.summary_export({}, {}, [], False, "pdf")


def test_next_step_transfers_work_between_roles():
    rent = events.State(rent_open=True, tenant="Синтетический клиент")
    assert workflow.next_step(rent, "manager", False, NUMBER)["action_url"] == "#rent"
    assert "менеджер" in workflow.next_step(rent, "dispatcher", False, NUMBER)["title"].lower()
    damaged = events.State(damaged=True)
    terminal = workflow.next_step(damaged, "terminal", False, NUMBER)
    assert terminal["action_url"].endswith("/inspection")
    assert workflow.next_step(damaged, "terminal", True, NUMBER)["action_url"] == "#repair"
    assert "action_url" not in workflow.next_step(damaged, "manager", False, NUMBER)
    repair = events.State(damaged=True, repair_open=True)
    assert workflow.next_step(repair, "terminal", True, NUMBER)["action_url"] == "#repair"
    accountant = workflow.next_step(events.State(), "accountant", False, NUMBER, 3)
    assert accountant["action_url"].startswith("/documents?")


def test_card_shows_only_valid_actions_and_mobile_order(scenario):
    _app, clients, _csrf = scenario
    manager = clients["manager"].get(f"/containers/{NUMBER}").text
    assert 'name="action" value="issue"' in manager
    assert 'name="action" value="return"' not in manager
    assert 'inputmode="decimal" data-money' in manager
    assert "Следующий шаг:" in manager
    terminal = clients["terminal"].get(f"/containers/{NUMBER}").text
    assert 'name="action" value="start"' not in terminal
    assert 'name="action" value="finish"' not in terminal
    dispatcher = clients["dispatcher"].get(f"/containers/{NUMBER}").text
    assert 'name="kind" value="ASSIGNED"' in dispatcher
    assert 'name="kind" value="UNASSIGNED"' not in dispatcher
    board = clients["manager"].get("/").text
    assert board.index('id="containers"') < board.index('class="stats"')
    assert board.index('class="stats"') < board.index('class="analytics-grid"')
    assert board.index('class="analytics-grid"') < board.index('id="finance"')
    assert 'class="dock-label">Документы</span>' in board
    for path in ("/summary", f"/containers/{NUMBER}"):
        assert 'class="notification-count"' in clients["manager"].get(path).text


def test_open_repair_shows_only_finish_and_money_hint(tmp_path):
    _app, _passwords, terminal, csrf = setup_damaged(tmp_path, key="t35-repair")
    start_ok(terminal, csrf, key="t35-repair-start")
    card = terminal.get(f"/containers/{NUMBER}").text
    assert 'name="action" value="finish"' in card
    assert 'name="action" value="start"' not in card
    assert 'inputmode="decimal" data-money' in card
    assert "Запятая автоматически заменяется точкой" in card


def test_empty_filtered_registry_has_reset_not_import(scenario):
    _app, clients, _csrf = scenario
    for role in ("manager", "dispatcher"):
        html = clients[role].get("/", params={"q": "NO-SUCH-CONTAINER"}).text
        assert "По фильтрам ничего не найдено" in html
        assert "Сбросить фильтры" in html
        assert "Пока нет ни одного контейнера" not in html
        assert "Импортируйте реестр" not in html


def test_summary_event_is_link_to_exact_history_row(scenario):
    _app, clients, _csrf = scenario
    html = clients["manager"].get(
        "/summary", params={"as_of": "2026-12-06T00:00"}
    ).text
    assert re.search(
        rf'href="/containers/{NUMBER}\?as_of=[^"]+#event-\d+"', html
    )


def test_import_preview_filters_and_paginates_large_book(scenario):
    _app, clients, csrf = scenario
    data = (ROOT / "fixtures" / "large.xlsx").read_bytes()
    response = clients["dispatcher"].post(
        "/imports/preview", data={"csrf": csrf["dispatcher"]},
        files={"file": ("large.xlsx", data, "application/octet-stream")},
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    url = response.headers["location"]
    page2 = clients["dispatcher"].get(url, params={"page": 2}).text
    assert page2.count('class="row-ok"') == 50
    assert "Назад" in page2 and "Вперёд" in page2
    filtered = clients["dispatcher"].get(
        url, params={"q": "CSQU", "result": "OK"}
    ).text
    assert "Найдено строк: 1 из 1000" in filtered
    assert filtered.count('class="row-ok"') == 1
    demo = clients["dispatcher"].get("/imports/1", params={"result": "CHECK_DIGIT"}).text
    assert "Ошибка контрольной цифры" in demo
    assert '<small class="technical-code mono">CHECK_DIGIT</small>' in demo
    assert demo.count('class="row-check_digit"') == 1


def test_local_js_and_css_cover_comma_print_and_mobile_cards():
    js = (ROOT / "app" / "static" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    assert 'replaceAll(",", ".")' in js
    assert "window.print()" in js
    assert "https://" not in js and "http://" not in js
    assert "@media print" in css
    assert ".mobile-cards" in css
    assert "content: attr(data-label)" in css
