"""C4 monitoring API authorization and response tests."""

import pytest
from fastapi import FastAPI, Header, HTTPException
from fastapi.testclient import TestClient

from components.c4_trust.monitoring_api import (
    MonitoringAccess,
    build_c4_monitoring_router,
)
from components.c4_trust.postgres_monitoring import PostgresC4Monitoring
from shared.enums import SourceOrigin

URL = "/api/v1/c4/monitoring/summary"
AUTH = {"Authorization": "Bearer test-only"}


def make_client(monkeypatch, scope=None, fail=False):
    calls = {
        "sessions": 0,
        "queries": [],
    }

    if scope is None:
        scope = MonitoringAccess(
            allowed_origins=frozenset({SourceOrigin.SIMULATED}),
            allowed_zones=frozenset({"Z01"}),
        )

    def authorize(authorization: str | None = Header(default=None)):
        if authorization != "Bearer test-only":
            raise HTTPException(
                status_code=401,
                detail="Authentication required",
            )

        return scope

    class FakeSession:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def session_factory():
        calls["sessions"] += 1
        return FakeSession()

    def fake_summary(self, **kwargs):
        calls["queries"].append(kwargs)

        if fail:
            raise RuntimeError("Private internal database error")

        return {
            "source_origin": kwargs["source_origin"].value,
            "zone_id": kwargs["zone_id"],
            "security": {"total_events": 5},
        }

    monkeypatch.setattr(
        PostgresC4Monitoring,
        "summary",
        fake_summary,
    )

    app = FastAPI()

    app.include_router(
        build_c4_monitoring_router(
            session_factory=session_factory,
            authorize=authorize,
        )
    )

    return TestClient(app), calls


def test_monitoring_api_requires_authentication(monkeypatch):
    client, calls = make_client(monkeypatch)

    response = client.get(
        URL,
        params={"source": "SIMULATED", "zone": "Z01"},
    )

    assert response.status_code == 401
    assert calls["sessions"] == 0


@pytest.mark.parametrize(
    "params",
    [
        {"source": "PHYSICAL_DEMO", "zone": "Z01"},
        {"source": "SIMULATED", "zone": "Z99"},
        {"source": "SIMULATED"},
    ],
)
def test_monitoring_api_denies_unauthorized_scope(
    monkeypatch,
    params,
):
    client, calls = make_client(monkeypatch)

    response = client.get(URL, params=params, headers=AUTH)

    assert response.status_code == 403
    assert calls["sessions"] == 0
    assert calls["queries"] == []


def test_monitoring_api_returns_authorized_summary(monkeypatch):
    client, calls = make_client(monkeypatch)

    response = client.get(
        URL,
        params={
            "source": "SIMULATED",
            "zone": "Z01",
            "window_hours": 24,
        },
        headers=AUTH,
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["status"] == "AVAILABLE"
    assert response.json()["security"]["total_events"] == 5

    query = calls["queries"][0]

    assert query["zone_id"] == "Z01"
    assert query["source_origin"] is SourceOrigin.SIMULATED
    assert (
        query["window_end"] - query["window_start"]
    ).total_seconds() == 86400


def test_monitoring_api_explicit_all_zone_access(monkeypatch):
    scope = MonitoringAccess(
        allowed_origins=frozenset({SourceOrigin.SIMULATED}),
        allow_all_zones=True,
    )

    client, calls = make_client(monkeypatch, scope=scope)

    response = client.get(
        URL,
        params={"source": "SIMULATED"},
        headers=AUTH,
    )

    assert response.status_code == 200
    assert calls["queries"][0]["zone_id"] is None


@pytest.mark.parametrize(
    "params",
    [
        {
            "source": "SIMULATED",
            "zone": "Z01",
            "window_hours": 9999,
        },
        {
            "source": "SIMULATED",
            "zone": "../invalid",
        },
        {
            "source": "ALL",
            "zone": "Z01",
        },
    ],
)
def test_monitoring_api_rejects_invalid_filters(
    monkeypatch,
    params,
):
    client, calls = make_client(monkeypatch)

    response = client.get(URL, params=params, headers=AUTH)

    assert 400 <= response.status_code < 500
    assert calls["sessions"] == 0


def test_monitoring_api_hides_internal_database_errors(monkeypatch):
    client, _ = make_client(monkeypatch, fail=True)

    response = client.get(
        URL,
        params={"source": "SIMULATED", "zone": "Z01"},
        headers=AUTH,
    )

    assert response.status_code == 503
    assert response.json()["detail"] == (
        "C4 monitoring store unavailable"
    )
    assert "Private internal" not in response.text
