"""Пункт 10: PWA — манифест, локальная иконка, theme-color."""
import json
from pathlib import Path

from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts


STATIC = Path(__file__).resolve().parent.parent / "app" / "static"


def make_client(tmp_path, role="manager"):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post(
        "/login",
        data={"login": role, "password": passwords[role]},
        follow_redirects=False,
    )
    return app, client


def test_manifest_served_and_valid(tmp_path):
    app, client = make_client(tmp_path)
    resp = client.get("/static/manifest.webmanifest")
    assert resp.status_code == 200
    manifest = json.loads(resp.content.decode("utf-8"))
    assert manifest["name"] == "Где мой контейнер?"
    assert manifest["short_name"]
    assert manifest["lang"] == "ru"
    assert manifest["start_url"] == "/"
    assert manifest["display"] == "standalone"
    assert manifest["theme_color"].startswith("#")
    icons = manifest["icons"]
    assert icons, "в манифесте должна быть иконка"
    for icon in icons:
        src = icon["src"]
        assert src.startswith("/static/")
        assert (STATIC / src.rsplit("/", 1)[-1]).is_file()
        icon_resp = client.get(src)
        assert icon_resp.status_code == 200


def test_base_template_links_manifest_and_theme_color(tmp_path):
    _, client = make_client(tmp_path)
    html = client.get("/").text
    assert '<link rel="manifest" href="/static/manifest.webmanifest">' in html
    assert '<meta name="theme-color" content="' in html
    assert 'rel="icon"' in html


def test_icon_is_local_svg_without_external_refs(tmp_path):
    icon = (STATIC / "icon.svg").read_text(encoding="utf-8")
    assert icon.lstrip().startswith("<svg")
    without_xmlns = icon.replace('xmlns="http://www.w3.org/2000/svg"', "")
    assert "http://" not in without_xmlns
    assert "https://" not in without_xmlns
    _, client = make_client(tmp_path)
    resp = client.get("/static/icon.svg")
    assert resp.status_code == 200
    assert "image/svg" in resp.headers["content-type"]
