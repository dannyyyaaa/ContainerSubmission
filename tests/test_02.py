from fastapi.testclient import TestClient

from app.main import create_app
from tools.accounts import create_accounts


def make_client(tmp_path, role="dispatcher"):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    passwords = create_accounts(app.state.config["db_path"])
    client = TestClient(app)
    client.post("/login", data={"login": role, "password": passwords[role]})
    return client


def test_index_elements(tmp_path):
    response = make_client(tmp_path).get("/")
    assert response.status_code == 200
    html = response.text
    assert 'lang="ru"' in html
    assert "viewport" in html
    assert "Где мой контейнер?" in html
    assert 'action="/"' in html
    assert 'name="q"' in html
    assert "/import" in html
    assert "<nav>" in html
    assert "Пока нет ни одного контейнера" in html


def test_no_external_resources(tmp_path):
    response = make_client(tmp_path).get("/")
    html = response.text
    assert "http://" not in html
    assert "https://" not in html
    assert "/static/style.css" in html
    assert '<script src="/static/app.js" defer></script>' in html
    assert html.count("<script") == 1


def test_health_still_works(tmp_path):
    response = make_client(tmp_path).get("/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
