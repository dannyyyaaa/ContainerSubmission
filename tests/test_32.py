"""Метки статусов «фуры»: макрос SVG, доска и единый источник цветов."""
import re
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from app.status_style import STATUS_STYLE, TRUCK_CAB
from test_24 import NUMBER, make_clients, run_chronology

ROOT = Path(__file__).resolve().parents[1]

LABELS = {
    "in_use": ("в работе", "#1f7a50", "#ffffff"),
    "idle": ("простой", "#3d5fbf", "#ffffff"),
    "repair": ("в ремонте", "#d49a1f", "#1a1206"),
    "damaged": ("повреждён", "#b8382f", "#ffffff"),
    "unknown": ("нет данных", "#6b7280", "#ffffff"),
}


def render_truck(status, size="sm"):
    env = Environment(
        loader=FileSystemLoader(str(ROOT / "app" / "templates")),
        autoescape=True,
    )
    env.globals["STATUS_STYLE"] = STATUS_STYLE
    env.globals["TRUCK_CAB"] = TRUCK_CAB
    env.globals["TRUCK_WINDOW"] = "#e8ecf3"
    template = env.get_template("_status_truck.html")
    return str(template.module.status_truck(status, size)).strip()


def test_macro_renders_svg_for_all_statuses():
    for status, (label, body, ink) in LABELS.items():
        svg = render_truck(status)
        assert svg.startswith("<svg")
        assert 'role="img"' in svg
        assert f'aria-label="Статус: {label}"' in svg
        assert f'fill="{body}"' in svg
        assert f'fill="{ink}">{label}</text>' in svg
        assert f"st-{status}" in svg
        assert f'fill="{TRUCK_CAB}"' in svg


def test_macro_sizes():
    compact = render_truck("in_use", "sm")
    assert 'height="26"' in compact
    large = render_truck("in_use", "lg")
    assert 'height="44"' in large


def test_status_style_covers_five_statuses_with_aa_contrast():
    assert set(STATUS_STYLE) == set(LABELS)
    for status, (label, body, ink) in LABELS.items():
        style = STATUS_STYLE[status]
        assert style["label"] == label
        assert style["body"] == body
        assert style["ink"] == ink


def test_board_shows_truck_svg_for_in_use_container(tmp_path):
    _app, clients, csrf = make_clients(tmp_path, "t32-truck")
    run_chronology(clients, csrf, "t32-truck")
    html = clients["dispatcher"].get(
        "/", params={"q": NUMBER, "as_of": "2026-12-05T09:43"}
    ).text
    row = re.search(
        r'<tr class="container-item">.*?</tr>', html, re.DOTALL
    ).group(0)
    assert NUMBER in row
    svg = re.search(
        r'<svg class="status-truck status-truck-sm st-in_use".*?</svg>',
        row, re.DOTALL,
    ).group(0)
    assert 'aria-label="Статус: в работе"' in svg
    assert ">в работе</text>" in svg
    assert 'fill="#1f7a50"' in svg


def test_summary_and_card_use_truck_svg(tmp_path):
    _app, clients, csrf = make_clients(tmp_path, "t32-pages")
    run_chronology(clients, csrf, "t32-pages")
    params = {"as_of": "2026-12-05T09:43"}
    card = clients["dispatcher"].get(
        f"/containers/{NUMBER}", params=params
    ).text
    assert 'class="status-truck status-truck-lg st-in_use"' in card
    assert ">в работе</text>" in card
    fleet = clients["dispatcher"].get("/summary", params=params).text
    group = re.search(
        r'data-group="in_use".*?</tr>', fleet, re.DOTALL
    ).group(0)
    assert 'class="status-truck status-truck-sm st-in_use"' in group
    dashboard = clients["dispatcher"].get("/", params=params).text
    kpi = re.search(
        r'<a class="stat stat-info[^>]*>.*?</a>', dashboard, re.DOTALL
    ).group(0)
    assert 'data-stat="in_use"' in kpi
    assert 'class="status-truck status-truck-sm st-in_use"' in kpi
