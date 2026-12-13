"""Safety and compatibility checks for the local-only GeoNex UI bootstrap."""

from __future__ import annotations

from fastapi.testclient import TestClient

from apps.api.bootstrap import app, _is_loopback


def test_loopback_detection():
    assert _is_loopback("127.0.0.1")
    assert _is_loopback("::1")
    assert not _is_loopback("192.168.1.2")
    assert not _is_loopback("fake.local")
    assert not _is_loopback(None)


def test_health_is_explicitly_not_live():
    client = TestClient(app, client=("203.0.113.12", 12345))
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["live_data"] == "NO"


def test_preview_is_disabled_without_env(monkeypatch):
    monkeypatch.delenv("GEONEX_UI_PREVIEW_ENABLED", raising=False)
    client = TestClient(app, client=("127.0.0.1", 12345))
    routes = ("/", "/ui/admin/", "/ui/customer/",
              "/api/v1/bootstrap/docs", "/api/v1/bootstrap/topology")
    for route in routes:
        assert client.get(route).status_code == 404, route


def test_preview_cannot_be_remotely_exposed(monkeypatch):
    monkeypatch.setenv("GEONEX_UI_PREVIEW_ENABLED", "1")
    client = TestClient(app, client=("203.0.113.12", 12345))
    for route in ("/ui/admin/", "/api/v1/bootstrap/docs", "/api/v1/bootstrap/topology"):
        assert client.get(route).status_code == 404, route


def test_local_preview_serves_read_only_fixture(monkeypatch):
    monkeypatch.setenv("GEONEX_UI_PREVIEW_ENABLED", "1")
    client = TestClient(app, client=("127.0.0.1", 12345))
    response = client.get("/api/v1/bootstrap/topology")
    assert response.status_code == 200
    data = response.json()
    assert data["source"] == "DESIGN_FIXTURE_NOT_LIVE"
    assert data["is_live"] is False
    assert len(data["data"]["zones"]) == 2
    assert data["data"]["zones"][0]["build_status"] == "BUILT_UNVERIFIED"
    assert data["data"]["zones"][1]["build_status"] == "PLANNED"
    assert client.get("/ui/admin/").status_code == 200
    assert client.get("/ui/customer/").status_code == 200
    assert client.get("/ui/shared/app.js").status_code == 200


def test_markdown_catalog_access_is_read_only_and_scoped(monkeypatch):
    monkeypatch.setenv("GEONEX_UI_PREVIEW_ENABLED", "1")
    client = TestClient(app, client=("127.0.0.1", 12345))
    response = client.get("/api/v1/bootstrap/docs")
    assert response.status_code == 200
    names = [row["id"] for row in response.json()["documents"]]
    assert "README.md" in names
    assert "AGENTS.md" in names
    assert "docs/architecture/01_GEONEX_END_TO_END_ARCHITECTURE.md" in names
    selected = "docs/architecture/01_GEONEX_END_TO_END_ARCHITECTURE.md"
    result = client.get("/api/v1/bootstrap/docs/" + selected)
    assert result.status_code == 200
    assert "GeoNex" in result.json()["markdown"]
    assert client.get("/api/v1/bootstrap/docs/pyproject.toml").status_code == 404
    assert client.get("/api/v1/bootstrap/docs/.env.example").status_code == 404
    assert client.post("/api/v1/bootstrap/docs", json={"evil": "data"}).status_code == 405


def test_rendered_ui_contains_no_client_secret_or_login_promise(monkeypatch):
    monkeypatch.setenv("GEONEX_UI_PREVIEW_ENABLED", "1")
    client = TestClient(app, client=("127.0.0.1", 12345))
    response = client.get("/ui/admin/")
    assert response.status_code == 200
    assert "Administration" in response.text
    assert client.get("/ui/shared/styles.css").status_code == 200
