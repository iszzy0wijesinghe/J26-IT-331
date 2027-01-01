"""HTTP endpoint tests for the GeoNex C3 dashboard."""

import pytest
from fastapi.testclient import TestClient

from components.c3_forecasting.api import (
    dashboard_api,
)
from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
)


@pytest.fixture
def client():

    with TestClient(dashboard_api.app) as test_client:
        yield test_client


def test_overview_endpoint(
    client,
    monkeypatch,
):

    monkeypatch.setattr(
        dashboard_api,
        "get_dashboard_overview",
        lambda: {
            "status": ("NO_ACTIVE_FORECASTS"),
            "production_approval": False,
        },
    )

    response = client.get("/api/c3/dashboard/overview")

    assert response.status_code == 200

    assert response.json()["status"] == "NO_ACTIVE_FORECASTS"


def test_scheduler_endpoint(
    client,
    monkeypatch,
):

    monkeypatch.setattr(
        dashboard_api,
        "get_scheduler_overview",
        lambda: {
            "status": "COMPLETED",
            "failed_stage_count": 0,
        },
    )

    response = client.get("/api/c3/dashboard/scheduler")

    assert response.status_code == 200

    assert response.json()["failed_stage_count"] == 0


@pytest.mark.parametrize(
    ("endpoint", "reader"),
    [
        (
            "overview",
            "get_dashboard_overview",
        ),
        (
            "scheduler",
            "get_scheduler_overview",
        ),
    ],
)
def test_integrity_failure_response(
    client,
    monkeypatch,
    endpoint,
    reader,
):

    def fail():

        raise DashboardIntegrityError("Private report path.")

    monkeypatch.setattr(
        dashboard_api,
        reader,
        fail,
    )

    response = client.get(f"/api/c3/dashboard/{endpoint}")

    assert response.status_code == 503

    assert response.json()["detail"]["code"] == ("C3_PUBLICATION_UNAVAILABLE")

    assert "Private report path." not in response.text


def test_cache_disabled(
    client,
    monkeypatch,
):

    monkeypatch.setattr(
        dashboard_api,
        "get_dashboard_overview",
        lambda: {
            "status": "STALE_PUBLICATION",
        },
    )

    response = client.get("/api/c3/dashboard/overview")

    assert response.headers["cache-control"] == "no-store"


def test_dashboard_read_only(
    client,
):

    response = client.post("/api/c3/dashboard/overview")

    assert response.status_code == 405


def test_timeline_endpoint(
    client,
    monkeypatch,
):

    monkeypatch.setattr(
        dashboard_api,
        "get_dashboard_timeline",
        lambda: {
            "status": ("NO_ACTIVE_FORECASTS"),
            "available_forecast_count": 0,
            "days": [],
        },
    )

    response = client.get("/api/c3/dashboard/timeline")

    assert response.status_code == 200

    assert response.json()["available_forecast_count"] == 0

    assert response.json()["days"] == []

    assert response.headers["cache-control"] == "no-store"


def test_readiness_endpoint(
    client,
    monkeypatch,
):

    monkeypatch.setattr(
        dashboard_api,
        "get_dashboard_readiness",
        lambda: {
            "status": ("NO_REGISTERED_SENSORS"),
            "registered_sensor_count": 0,
            "primary_sensor_ready_fraction": None,
            "production_approval": False,
        },
    )

    response = client.get("/api/c3/dashboard/readiness")

    assert response.status_code == 200

    result = response.json()

    assert result["registered_sensor_count"] == 0

    assert result["primary_sensor_ready_fraction"] is None

    assert result["production_approval"] is False
