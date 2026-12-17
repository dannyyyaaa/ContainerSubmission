from fastapi.testclient import TestClient

from app.main import create_app


PREFIX = "/__space/backend"


def test_space_prefix_serves_health_login_and_static(tmp_path):
    client = TestClient(create_app({"env": "test", "data_dir": tmp_path, "space_prefix": True}))
    assert client.get(PREFIX + "/health").json() == {"ok": True}
    response = client.get(PREFIX + "/login")
    assert response.status_code == 200
    assert f'action="{PREFIX}/login"' in response.text
    assert f'href="{PREFIX}/static/style.css"' in response.text
    assert f'src="{PREFIX}/static/app.js"' in response.text
    assert 'href="/static/' not in response.text
    assert client.get(PREFIX + "/static/style.css").status_code == 200
    script = client.get(PREFIX + "/static/app.js")
    assert 'new URL(form.getAttribute("action"), window.location.href)' in script.text


def test_space_prefix_updates_redirects_without_changing_local_routes(tmp_path):
    client = TestClient(create_app({"env": "test", "data_dir": tmp_path, "space_prefix": True}))
    response = client.get(PREFIX + "/", follow_redirects=False)
    assert response.status_code == 200
    assert f'location.replace("{PREFIX}/login")' in response.text
    assert client.get("/health").json() == {"ok": True}
    assert client.get("/login").status_code == 200
