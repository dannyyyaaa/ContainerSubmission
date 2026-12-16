"""UX-аудит 16.12: закреплённый док, якорь внимания, группа «В аренде»,
открытые аренды в финансах и компактные мобильные карточки."""
import re
from pathlib import Path

import pytest

from test_24 import NUMBER, arrive, make_clients

ROOT = Path(__file__).resolve().parents[1]
TENANT = "Уралсиб"
AS_OF = "2026-12-16T12:00"


@pytest.fixture(scope="module")
def scenario(tmp_path_factory):
    """Один контейнер с открытой арендой: выдача 10.12, возврата нет."""
    app, clients, csrf = make_clients(tmp_path_factory.mktemp("ux"), "t36")
    arrive(clients, csrf, "t36")
    response = clients["manager"].post(
        f"/containers/{NUMBER}/rent",
        data={
            "action": "issue", "occurred_at": "2026-12-10T09:00",
            "csrf": csrf["manager"], "request_key": "t36-issue",
            "tenant": TENANT, "rate": "1000.00", "free_days": "1",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303, response.text
    return app, clients, csrf


def test_rent_chip_filter_and_badge_on_board(scenario):
    _app, clients, _csrf = scenario
    board = clients["manager"].get("/", params={"as_of": AS_OF}).text
    assert re.search(r">В аренде <span class=\"filter-count\">1</span>", board)
    assert f'<span class="rent-badge">аренда: {TENANT}</span>' in board
    rented = clients["manager"].get(
        "/", params={"as_of": AS_OF, "rent": "yes"}
    ).text
    assert rented.count('class="container-item"') == 1
    assert NUMBER in rented
    empty = clients["manager"].get(
        "/", params={"as_of": "2026-11-16T12:00", "rent": "yes"}
    ).text
    assert "По фильтрам ничего не найдено" in empty


def test_rent_filter_applies_to_registry_export(scenario):
    _app, clients, _csrf = scenario
    response = clients["dispatcher"].get(
        "/export/registry",
        params={"as_of": AS_OF, "rent": "yes", "format": "csv"},
    )
    assert response.status_code == 200
    text = response.content.decode("utf-8-sig")
    assert NUMBER in text and "ABCU" not in text


def test_open_rental_listed_in_tenant_finance_block(scenario):
    """Уралсиб виден в финансах до возврата: оценка 6 платных дней по 1000."""
    _app, clients, _csrf = scenario
    for path in ("/", "/finance"):
        html = clients["manager"].get(path, params={"as_of": AS_OF}).text
        assert "Аренда открыта" in html
        assert TENANT in html
        assert "≈ 6 000,00 руб." in html
        assert "с 10.12.2026, 7 дн." in html
    before = clients["manager"].get(
        "/finance", params={"as_of": "2026-12-09T12:00"}
    ).text
    assert "Аренда открыта" not in before
    assert "За выбранный период нет начислений." in before


def test_attention_anchor_offset_and_compact_mobile_cards():
    css = (ROOT / "app" / "static" / "style.css").read_text(encoding="utf-8")
    anchor = re.search(r"#attention,\s*\n#containers,\s*\n#finance\s*\{([^}]+)\}", css)
    assert anchor and "scroll-margin-top" in anchor.group(1)
    mobile = css[css.rindex("@media (max-width: 640px)"):]
    assert ".mobile-cards td.cell-empty" in mobile
    dock = re.search(r"\.dock-shell\s*\{([^}]+)\}", mobile)
    assert dock and "position: fixed" in dock.group(1)
