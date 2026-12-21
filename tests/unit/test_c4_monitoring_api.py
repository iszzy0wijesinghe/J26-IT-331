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


def make_client(
    monkeypatch,
    scope=None,
    fail=False,
    *,
    snapshot_enabled=False,
    snapshot_fail=False,
):
    calls = {
        "sessions": 0,
        "queries": [],
        "snapshots": [],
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

    def fake_ingestion_snapshot(session, as_of):
        assert isinstance(session, FakeSession)

        calls["snapshots"].append(as_of)

        if snapshot_fail:
            raise RuntimeError("Private ingestion snapshot error")

        return {
            "scope": "GLOBAL_INBOX_CURRENT",
            "capacity": {
                "stored_records": 24,
                "max_stored_total": 10000,
            },
            "blocked_before_staging_count": None,
            "production_approved": False,
        }

    app = FastAPI()

    app.include_router(
        build_c4_monitoring_router(
            session_factory=session_factory,
            authorize=authorize,
            ingestion_snapshot=(
                fake_ingestion_snapshot
                if snapshot_enabled
                else None
            ),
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



def make_global_monitoring_scope():
    return MonitoringAccess(
        allowed_origins=frozenset({
            SourceOrigin.SIMULATED
        }),
        allow_all_zones=True,
        allow_global_ingestion=True,
    )


def test_global_ingestion_snapshot_available(monkeypatch):
    client, calls = make_client(
        monkeypatch,
        scope=make_global_monitoring_scope(),
        snapshot_enabled=True,
    )

    response = client.get(
        URL,
        params={"source": "SIMULATED"},
        headers=AUTH,
    )

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"

    data = response.json()

    assert data["ingestion"]["scope"] == (
        "GLOBAL_INBOX_CURRENT"
    )

    assert data["ingestion"]["capacity"]["stored_records"] == 24

    assert data["ingestion"]["blocked_before_staging_count"] is None

    assert data["ingestion"]["production_approved"] is False

    assert calls["sessions"] == 1
    assert len(calls["snapshots"]) == 1

    assert calls["snapshots"][0] == (
        calls["queries"][0]["window_end"]
    )


@pytest.mark.parametrize(
    "scope, params",
    [
        (
            MonitoringAccess(
                allowed_origins=frozenset({
                    SourceOrigin.SIMULATED
                }),
                allow_all_zones=True,
            ),
            {"source": "SIMULATED"},
        ),
        (
            MonitoringAccess(
                allowed_origins=frozenset({
                    SourceOrigin.SIMULATED
                }),
                allowed_zones=frozenset({"Z01"}),
                allow_global_ingestion=True,
            ),
            {"source": "SIMULATED", "zone": "Z01"},
        ),
        (
            make_global_monitoring_scope(),
            {"source": "SIMULATED", "zone": "Z01"},
        ),
        (
            MonitoringAccess(
                allowed_origins=frozenset({
                    SourceOrigin.PHYSICAL_DEMO
                }),
                allow_all_zones=True,
                allow_global_ingestion=True,
            ),
            {"source": "PHYSICAL_DEMO"},
        ),
    ],
)
def test_global_ingestion_snapshot_hidden(
    monkeypatch,
    scope,
    params,
):
    client, calls = make_client(
        monkeypatch,
        scope=scope,
        snapshot_enabled=True,
    )

    response = client.get(
        URL,
        params=params,
        headers=AUTH,
    )

    assert response.status_code == 200
    assert "ingestion" not in response.json()
    assert calls["snapshots"] == []


@pytest.mark.parametrize(
    "headers, source, expected_status",
    [
        ({}, "SIMULATED", 401),
        (AUTH, "PHYSICAL_DEMO", 403),
    ],
)
def test_global_ingestion_snapshot_access_denied(
    monkeypatch,
    headers,
    source,
    expected_status,
):
    client, calls = make_client(
        monkeypatch,
        scope=make_global_monitoring_scope(),
        snapshot_enabled=True,
    )

    response = client.get(
        URL,
        params={"source": source},
        headers=headers,
    )

    assert response.status_code == expected_status

    assert calls["sessions"] == 0
    assert calls["snapshots"] == []


def test_global_ingestion_snapshot_failure(monkeypatch):
    client, calls = make_client(
        monkeypatch,
        scope=make_global_monitoring_scope(),
        snapshot_enabled=True,
        snapshot_fail=True,
    )

    response = client.get(
        URL,
        params={"source": "SIMULATED"},
        headers=AUTH,
    )

    assert response.status_code == 503

    assert response.json()["detail"] == (
        "C4 monitoring store unavailable"
    )

    assert "Private ingestion" not in response.text

    assert len(calls["snapshots"]) == 1


def test_global_ingestion_snapshot_optional(monkeypatch):
    client, calls = make_client(
        monkeypatch,
        scope=make_global_monitoring_scope(),
    )

    response = client.get(
        URL,
        params={"source": "SIMULATED"},
        headers=AUTH,
    )

    assert response.status_code == 200
    assert "ingestion" not in response.json()
    assert calls["snapshots"] == []

