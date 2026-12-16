"""Общий срез состояния и финансы за включительный московский период."""
import re
from datetime import date
from pathlib import Path

import pytest

from app import summary
from test_24 import NUMBER, make_clients, run_chronology

ROOT = Path(__file__).resolve().parents[1]
PARAMS = {
    "as_of": "2026-12-06T00:00",
    "period_from": "2026-12-01",
    "period_to": "2026-12-31",
}


def stat(html, key):
    match = re.search(rf'data-stat="{key}">(\d+)<', html)
    assert match
    return int(match.group(1))


def group_count(html, key):
    match = re.search(
        rf'data-group="{key}".*?<td class="count">(\d+)</td>', html, re.DOTALL
    )
    assert match
    return int(match.group(1))


def board_status(html):
    match = re.search(
        NUMBER + r'.*?<svg class="status-truck status-truck-sm st-([a-z_]+)"',
        html, re.DOTALL
    )
    assert match
    return match.group(1)


def finance_value(html, key):
    match = re.search(rf'data-finance="{key}">([^<]+)<', html)
    assert match
    return match.group(1)


def assert_same_state(clients, as_of, expected, shown_at):
    params = {"q": NUMBER, "as_of": as_of}
    board = clients["dispatcher"].get("/", params=params)
    assert board.status_code == 200
    assert board_status(board.text) == expected
    assert f"Состояние на {shown_at}" in board.text
    assert stat(board.text, expected) == 1

    filtered = clients["dispatcher"].get(
        "/", params={"as_of": as_of, "status": expected}
    ).text
    assert stat(filtered, expected) == filtered.count('class="container-item"') == 1
    chip = re.search(
        rf'<a class="chip-filter[^"]*" href="/\?status={expected}[^\"]*">'
        rf'[^<]*<span class="filter-count">(\d+)</span>',
        board.text,
        re.DOTALL,
    )
    assert chip and int(chip.group(1)) == 1

    card = clients["dispatcher"].get(
        f"/containers/{NUMBER}", params={"as_of": as_of}
    ).text
    assert f'class="status-truck status-truck-lg st-{expected}"' in card
    assert f"Состояние на {shown_at}" in card

    fleet = clients["dispatcher"].get("/summary", params={"as_of": as_of}).text
    assert group_count(fleet, expected) == 1
    assert f"Состояние на {shown_at}" in fleet
    assert re.search(rf'data-group="{expected}".*?{NUMBER}', fleet, re.DOTALL)
    return card


def test_future_events_have_same_slice_everywhere(tmp_path):
    _app, clients, csrf = make_clients(tmp_path, "t28-state")
    run_chronology(clients, csrf, "t28-state")
    card = assert_same_state(
        clients, "2026-12-05T09:43", "in_use", "05.12.2026 09:43"
    )
    assert re.search(
        r'class="history-row after-slice"[^>]*data-kind="RETURNED"', card
    )
    assert "после среза" in card
    assert_same_state(
        clients, "2026-12-06T00:00", "idle", "06.12.2026 00:00"
    )


def test_default_slice_is_current_moscow_time(tmp_path, monkeypatch):
    _app, clients, csrf = make_clients(tmp_path, "t28-now")
    run_chronology(clients, csrf, "t28-now")
    monkeypatch.setattr(
        "app.main.events.utc_now", lambda: "2026-12-05T06:43:00Z"
    )
    assert_same_state(clients, None, "in_use", "05.12.2026 09:43")


def test_finances_roles_and_matching_pages(tmp_path):
    _app, clients, csrf = make_clients(tmp_path, "t28-roles")
    run_chronology(clients, csrf, "t28-roles")
    for role in ("manager", "accountant"):
        for path in ("/", "/summary"):
            response = clients[role].get(path, params=PARAMS)
            assert response.status_code == 200
            assert finance_value(response.text, "repair") == "3 200,00 руб."
            assert finance_value(response.text, "rental") == "4 500,00 руб."
            assert "Завершённых ремонтов: 1" in response.text
            assert "Возвратов: 1" in response.text
            compact = response.text.replace(" ", "")
            assert "3200,00" in compact and "4500,00" in compact
    for role in ("dispatcher", "terminal"):
        for path in ("/", "/summary"):
            response = clients[role].get(
                path, params=PARAMS, headers={"Accept": "application/json"}
            )
            assert response.status_code == 200
            assert "Финансы доступны менеджеру и бухгалтеру" in response.text
            assert 'data-finance="' not in response.text
            for amount in ("3 200,00", "4 500,00", "320000", "450000"):
                assert amount not in response.text


def post_rent(clients, csrf, action, at, key, **fields):
    payload = {
        "action": action,
        "occurred_at": at,
        "csrf": csrf["manager"],
        "request_key": key,
    }
    payload.update(fields)
    response = clients["manager"].post(
        f"/containers/{NUMBER}/rent", data=payload, follow_redirects=False
    )
    assert response.status_code == 303, response.text


def test_period_includes_december_31_2359_excludes_january_1(tmp_path):
    _app, clients, csrf = make_clients(tmp_path, "t28-bounds")
    run_chronology(clients, csrf, "t28-bounds")
    issue = {"tenant": "ООО «Демо»", "rate": "100.00", "free_days": "0"}
    returned = {"location": "Терминал Север", "load": "empty"}
    post_rent(
        clients, csrf, "issue", "2026-12-31T00:00", "t28-bounds-issue-dec", **issue
    )
    post_rent(
        clients, csrf, "return", "2026-12-31T23:59", "t28-bounds-return-dec",
        **returned,
    )
    post_rent(
        clients, csrf, "issue", "2027-01-01T00:00", "t28-bounds-issue-jan", **issue
    )
    post_rent(
        clients, csrf, "return", "2027-01-01T00:00", "t28-bounds-return-jan",
        **returned,
    )
    december = {
        "as_of": "2027-01-02T00:00",
        "period_from": "2026-12-01",
        "period_to": "2026-12-31",
    }
    for path in ("/", "/summary"):
        html = clients["manager"].get(path, params=december).text
        assert finance_value(html, "rental") == "4 600,00 руб."
        assert finance_value(html, "repair") == "3 200,00 руб."
        assert "Возвратов: 2" in html
    january = {**december, "period_from": "2027-01-01", "period_to": "2027-01-01"}
    html = clients["manager"].get("/", params=january).text
    assert finance_value(html, "rental") == "100,00 руб."
    assert finance_value(html, "repair") == "0,00 руб."
    assert "Возвратов: 1" in html


@pytest.mark.parametrize(
    "start,end,message",
    [
        ("2026-12-31", "2026-12-01", "не может быть раньше"),
        ("не-дата", "2026-12-31", "Не удалось распознать дату"),
        ("2026-01-01", "2027-01-02", "366 дней"),
    ],
)
def test_invalid_period_shows_default(
    tmp_path, monkeypatch, start, end, message
):
    _app, clients, _csrf = make_clients(tmp_path, f"t28-bad-{start}")
    monkeypatch.setattr(
        "app.main.events.utc_now", lambda: "2026-12-16T12:00:00Z"
    )
    for path in ("/", "/summary"):
        response = clients["manager"].get(
            path, params={"period_from": start, "period_to": end}
        )
        assert response.status_code == 200
        assert message in response.text
        assert 'name="period_from" value="2026-12-01"' in response.text
        assert 'name="period_to" value="2026-12-31"' in response.text


def test_quick_periods_and_366_day_limit():
    today = date(2026, 12, 16)
    quick = {item["key"]: item["period"] for item in summary.quick_periods(today)}
    assert quick["month"] == summary.Period(date(2026, 12, 1), date(2026, 12, 31))
    assert quick["previous"] == summary.Period(date(2026, 11, 1), date(2026, 11, 30))
    assert quick["30days"] == summary.Period(date(2026, 11, 17), today)
    assert quick["quarter"] == summary.Period(date(2026, 10, 1), date(2026, 12, 31))
    period, error = summary.resolve_period("2024-01-01", "2024-12-31", today)
    assert error is None and period.end_exclusive == date(2025, 1, 1)
    _period, error = summary.resolve_period("2024-01-01", "2025-01-01", today)
    assert "366 дней" in error


def test_mobile_dock_stays_fixed_and_does_not_cover_content():
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    assert "padding-bottom: 160px" in css
    mobile = css[css.rindex("@media (max-width: 640px)"):]
    dock = re.search(r"\.dock-shell\s*\{([^}]+)\}", mobile)
    assert dock, "в мобильной раскладке нет правила .dock-shell"
    assert "position: fixed" in dock.group(1)
    assert "bottom: 0" in dock.group(1)
    page = re.search(r"\.app-page\s*\{([^}]+)\}", mobile)
    assert page and "padding-bottom: 120px" in page.group(1)


def test_mobile_cards_do_not_overflow_fixed_height_wrapper():
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    block = re.search(
        r"\.table-wrap:has\(\.mobile-cards\)\s*\{([^}]+)\}", css
    )
    assert block
    assert "max-height: none" in block.group(1)
    assert "overflow: visible" in block.group(1)
