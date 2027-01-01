"""Shared GeoNex API integration tests for the C3 dashboard."""

import pytest
from fastapi.testclient import TestClient

from apps.api import bootstrap
from components.c3_forecasting.api import dashboard_api

ENDPOINTS = (
    (
        "overview",
        "get_dashboard_overview",
    ),
    (
        "timeline",
        "get_dashboard_timeline",
    ),
    (
        "readiness",
        "get_dashboard_readiness",
    ),
    (
        "scheduler",
        "get_scheduler_overview",
    ),
    (
        "research", 
        "get_dashboard_research"
    ),
)


@pytest.mark.parametrize(
    ("endpoint", "reader_name"),
    ENDPOINTS,
)
def test_c3_endpoint_registered(
    endpoint,
    reader_name,
    monkeypatch,
):
    """Verify router registration through its HTTP interface."""

    monkeypatch.setenv(
        "GEONEX_UI_PREVIEW_ENABLED",
        "1",
    )

    monkeypatch.setattr(
        bootstrap,
        "_is_loopback",
        lambda host: True,
    )

    monkeypatch.setattr(
        dashboard_api,
        reader_name,
        lambda: {
            "status": "TEST_RESPONSE",
            "production_approval": False,
        },
    )

    with TestClient(bootstrap.app) as client:

        response = client.get(
            f"/api/c3/dashboard/{endpoint}"
        )

    assert response.status_code == 200

    assert response.json()["status"] == "TEST_RESPONSE"

@pytest.mark.parametrize(
    ("endpoint", "reader_name"),
    ENDPOINTS,
)
def test_preview_disabled_blocks_endpoint(
    monkeypatch,
    endpoint,
    reader_name,
):
    """C3 resources must be unavailable when preview is disabled."""

    monkeypatch.delenv(
        "GEONEX_UI_PREVIEW_ENABLED",
        raising=False,
    )

    with TestClient(
        bootstrap.app
    ) as client:

        response = client.get(
            f"/api/c3/dashboard/{endpoint}"
        )

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("endpoint", "reader_name"),
    ENDPOINTS,
)
def test_non_loopback_client_blocked(
    monkeypatch,
    endpoint,
    reader_name,
):
    """The shared preview must reject non-loopback clients."""

    monkeypatch.setenv(
        "GEONEX_UI_PREVIEW_ENABLED",
        "1",
    )

    monkeypatch.setattr(
        bootstrap,
        "_is_loopback",
        lambda host: False,
    )

    with TestClient(
        bootstrap.app
    ) as client:

        response = client.get(
            f"/api/c3/dashboard/{endpoint}"
        )

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("endpoint", "reader_name"),
    ENDPOINTS,
)
def test_local_preview_endpoint(
    monkeypatch,
    endpoint,
    reader_name,
):
    """Allow read-only C3 access through the local preview."""

    monkeypatch.setenv(
        "GEONEX_UI_PREVIEW_ENABLED",
        "1",
    )

    monkeypatch.setattr(
        bootstrap,
        "_is_loopback",
        lambda host: True,
    )

    monkeypatch.setattr(
        dashboard_api,
        reader_name,
        lambda: {
            "status": "TEST_RESPONSE",
            "source_origin": "PHYSICAL_DEMO",
            "production_approval": False,
        },
    )

    with TestClient(
        bootstrap.app
    ) as client:

        response = client.get(
            f"/api/c3/dashboard/{endpoint}"
        )

    assert response.status_code == 200

    assert response.json()[
        "status"
    ] == "TEST_RESPONSE"

    assert response.json()[
        "production_approval"
    ] is False

    assert response.headers[
        "cache-control"
    ] == "no-store"


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("127.0.0.1", True),
        ("::1", True),
        ("192.168.1.10", False),
        ("10.0.0.10", False),
        ("8.8.8.8", False),
        ("localhost", False),
        (None, False),
    ],
)
def test_loopback_validation(
    host,
    expected,
):
    """Verify the existing preview loopback restriction."""

    assert (
        bootstrap._is_loopback(host)
        is expected
    )


def test_c3_endpoint_is_read_only(
    monkeypatch,
):
    """C3 dashboard endpoints must not expose write operations."""

    monkeypatch.setenv(
        "GEONEX_UI_PREVIEW_ENABLED",
        "1",
    )

    monkeypatch.setattr(
        bootstrap,
        "_is_loopback",
        lambda host: True,
    )

    with TestClient(
        bootstrap.app
    ) as client:

        response = client.post(
            "/api/c3/dashboard/overview"
        )

    assert response.status_code == 405