"""Финансовая аналитика менеджера и бухгалтера: отчёты, SVG и права."""
import re
from datetime import date

import pytest

from app import db, finance
from app.summary import Period
from test_24 import make_clients, run_chronology

PARAMS = {
    "as_of": "2026-12-06T00:00",
    "period_from": "2026-12-01",
    "period_to": "2026-12-31",
}


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    app, clients, csrf = make_clients(
        tmp_path_factory.mktemp("finance"), "t29-scenario"
    )
    run_chronology(clients, csrf, "t29-scenario")
    return app, clients


def kop(value):
    whole, cents = value.replace(" ", "").split(",")
    return int(whole) * 100 + int(cents)


def table_total(html, row_class, total_attribute):
    rows = re.findall(
        rf'class="{row_class}".*?(<td class="rub">[^<]+</td>.*?</tr>)',
        html,
        re.DOTALL,
    )
    amounts = [
        kop(re.findall(r'<td class="rub">([^<]+)</td>', row)[-1])
        for row in rows
    ]
    total = int(re.search(rf'data-{total_attribute}="(\d+)"', html).group(1))
    assert sum(amounts) == total
    return total


def test_manager_and_accountant_see_matching_dashboard_and_finance(scenario):
    _app, clients = scenario
    for role in ("manager", "accountant"):
        dashboard = clients[role].get("/", params=PARAMS)
        detail = clients[role].get("/finance", params=PARAMS)
        assert dashboard.status_code == detail.status_code == 200
        for response in (dashboard, detail):
            html = response.text
            assert 'data-finance="repair">3 200,00 руб.<' in html
            assert 'data-finance="rental">4 500,00 руб.<' in html
            assert "Средний ремонт: <strong" in html
            assert "3 200,00 руб." in html and "4 500,00 руб." in html
            assert "Возвратов: 1" in html and "Платные дни: 3" in html
            assert "Затраты и начисления по дням" in html
            assert "Затраты по подрядчикам" in html
            assert "Начислено по арендаторам" in html
            assert "ДемоСервис" in html and "ООО «Демо»" in html
            assert "Затраты и начисления считаются отдельно, итог не выводится." in html
            assert 'class="chart-cost"' in html and 'class="chart-charge"' in html
            assert 'class="donut-segment"' in html
            assert "нет данных" in html and "к предыдущему периоду" in html
            assert 'title="Финансы"' in html
        assert dashboard.text.count('class="finance-metric"') == 4
        assert 'href="/finance?as_of=2026-12-06T00%3A00&amp;period_from=2026-12-01&amp;period_to=2026-12-31"' in dashboard.text
        assert "Подробнее" in dashboard.text
        assert "Счета" in detail.text if role == "accountant" else "Открытые аренды" in detail.text


def test_detail_tables_and_donut_reconcile_to_cards(scenario):
    app, clients = scenario
    html = clients["manager"].get("/finance", params=PARAMS).text
    assert table_total(html, "cost-row", "cost-total") == 320000
    assert table_total(html, "charge-row", "charge-total") == 450000
    assert "вмятина двери" in html
    assert "05.12.2026" in html
    assert 'max-height: 480px' in (open("app/static/style.css", encoding="utf-8").read())
    conn = db.connect(app.state.config["db_path"])
    try:
        report = finance.build_report(
            conn, Period(date(2026, 12, 1), date(2026, 12, 31)),
            "2026-12-05T21:00:00Z",
        )
    finally:
        conn.close()
    assert sum(row["amount_kop"] for row in report["contractor_rows"]) == 320000
    assert sum(row["units"] for row in report["contractor_rows"]) == 1000
    assert sum(row["amount_kop"] for row in report["tenant_rows"]) == 450000
    assert len(report["bar_chart"]["points"]) == 31
    assert report["repair_total_kop"] == 320000
    assert report["rental_total_kop"] == 450000


def test_long_period_uses_weeks(scenario):
    _app, clients = scenario
    html = clients["manager"].get(
        "/finance",
        params={"period_from": "2026-01-01", "period_to": "2026-12-31"},
    ).text
    assert "Затраты и начисления по неделям" in html


def test_previous_period_change_and_zero():
    assert finance.previous_period(Period(date(2026, 12, 1), date(2026, 12, 31))) == Period(
        date(2026, 10, 31), date(2026, 11, 30)
    )
    assert finance.period_change(15000, 10000) == {
        "available": True, "arrow": "↑", "percent": "50%"
    }
    assert finance.period_change(5000, 10000) == {
        "available": True, "arrow": "↓", "percent": "50%"
    }
    assert finance.period_change(10000, 0)["available"] is False
    assert finance.period_change(0, 0)["available"] is False


def test_dispatcher_and_terminal_get_no_financial_data(scenario):
    _app, clients = scenario
    for role in ("dispatcher", "terminal"):
        dashboard = clients[role].get(
            "/", params=PARAMS, headers={"Accept": "application/json"}
        )
        assert dashboard.status_code == 200
        assert dashboard.text.count("Финансы доступны менеджеру и бухгалтеру") == 1
        assert 'title="Финансы"' not in dashboard.text
        assert 'href="/finance' not in dashboard.text
        assert 'data-finance="' not in dashboard.text
        for value in ("3 200,00", "4 500,00", "320000", "450000"):
            assert value not in dashboard.text
        detail = clients[role].get("/finance", params=PARAMS)
        assert detail.status_code == 403
        assert "Доступно менеджеру и бухгалтеру" in detail.text
        assert "3 200,00" not in detail.text and "4 500,00" not in detail.text


def test_invalid_finance_period_is_explained(scenario):
    _app, clients = scenario
    response = clients["manager"].get(
        "/finance", params={"period_from": "2026-12-31", "period_to": "2026-12-01"}
    )
    assert response.status_code == 200
    assert "Дата «По» не может быть раньше даты «С»" in response.text
    assert 'name="period_from" value="2026-12-01"' in response.text


def test_empty_period_has_repair_hint(scenario):
    _app, clients = scenario
    response = clients["manager"].get(
        "/finance", params={"period_from": "2026-11-01", "period_to": "2026-11-30"}
    )
    assert response.status_code == 200
    assert "за выбранный период нет завершённых ремонтов" in response.text
    assert 'data-finance="repair">0,00 руб.<' in response.text
