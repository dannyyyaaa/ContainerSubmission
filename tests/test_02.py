from fastapi.testclient import TestClient

from app.main import create_app


def make_client(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    return TestClient(app)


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
    assert "<script" not in html


def test_health_still_works(tmp_path):
    response = make_client(tmp_path).get("/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}
