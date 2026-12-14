from fastapi.testclient import TestClient

from app.main import create_app


def test_health_ok(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True}


def test_test_config_uses_tmp_path(tmp_path):
    app = create_app({"env": "test", "data_dir": tmp_path / "data"})
    cfg = app.state.config
    assert cfg["env"] == "test"
    assert cfg["data_dir"].is_dir()
    assert str(tmp_path) in str(cfg["data_dir"].resolve())
