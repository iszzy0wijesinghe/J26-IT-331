"""Tests for the GeoNex C3 dashboard readiness service."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.api import (
    dashboard_readiness_service as service,
)
from components.c3_forecasting.api.dashboard_service import (
    DashboardConfig,
    DashboardIntegrityError,
)
from components.c3_forecasting.model_lifecycle_manager import (
    canonical_sha256,
)


@pytest.fixture
def as_of():

    return datetime(
        2027,
        1,
        1,
        3,
        0,
        tzinfo=UTC,
    )


@pytest.fixture
def config():

    return DashboardConfig(
        policy_version="1.0.0",
        maximum_forecast_age_seconds=900,
    )


@pytest.fixture
def snapshot_context(
    as_of,
):

    origin = as_of - timedelta(seconds=120)

    history_start = origin - timedelta(days=7)

    completed_at = origin + timedelta(seconds=5)

    readiness = {
        "readiness_version": ("live-data-readiness-1.0.0"),
        "source_origin": "PHYSICAL_DEMO",
        "forecast_origin": origin.isoformat(),
        "history_start": (history_start.isoformat()),
        "status": "NO_REGISTERED_SENSORS",
        **{field: 0 for field in service.READINESS_COUNT_FIELDS},
        "any_primary_sensor_ready": False,
        "all_primary_sensors_ready": False,
        "reporting_schedule_coverage_assessed": False,
        "full_feature_schema_validated": False,
        "model_compatibility_validated": False,
        "production_approval": False,
        "sensors": [],
        "zones": [],
    }

    sensor_snapshot = {
        "snapshot_version": ("live-feature-snapshot-1.0.0"),
        "source_origin": "PHYSICAL_DEMO",
        "forecast_origin": origin.isoformat(),
        "history_start": (history_start.isoformat()),
        "status": "NO_READY_PRIMARY_SENSORS",
        "registered_sensor_count": 0,
        "ready_primary_sensor_count": 0,
        **{field: 0 for field in service.SNAPSHOT_COUNT_FIELDS},
        "registry_sha256": "a" * 64,
        "readiness": readiness,
        "production_approval": False,
    }

    sensor_snapshot["snapshot_sha256"] = canonical_sha256(sensor_snapshot)

    cross_snapshot = {
        "snapshot_version": ("live-cross-sensor-snapshot-1.0.0"),
        "source_origin": "PHYSICAL_DEMO",
        "forecast_origin": origin.isoformat(),
        "cross_sensor_status": ("NO_SENSOR_FEATURE_ROWS"),
        "cross_sensor_features_generated": False,
        "generated_zone_feature_row_count": 0,
        "total_zone_available_features": 0,
        "total_zone_missing_features": 0,
        "registry_sha256": "a" * 64,
        "parent_snapshot_sha256": sensor_snapshot["snapshot_sha256"],
        "production_approval": False,
    }

    cross_snapshot["snapshot_sha256"] = canonical_sha256(cross_snapshot)

    reference = {
        "run_id": "readiness-test-run",
        "completed_at": (completed_at.isoformat()),
    }

    timeline = {
        "forecast_origin": origin.isoformat(),
        "snapshot_sha256": cross_snapshot["snapshot_sha256"],
    }

    return {
        "reference": reference,
        "timeline": timeline,
        "sensor_snapshot": sensor_snapshot,
        "cross_snapshot": cross_snapshot,
    }


def build_overview(
    snapshot_context,
    config,
    as_of,
):

    return service.build_snapshot_readiness(
        reference=snapshot_context["reference"],
        timeline=snapshot_context["timeline"],
        sensor_snapshot=snapshot_context["sensor_snapshot"],
        cross_snapshot=snapshot_context["cross_snapshot"],
        source_origin="PHYSICAL_DEMO",
        config=config,
        as_of=as_of,
    )


def set_primary_sensor_counts(
    context,
    *,
    registered,
    ready,
):

    sensor_snapshot = context["sensor_snapshot"]

    readiness = sensor_snapshot["readiness"]

    readiness.update(
        {
            "registered_sensor_count": registered,
            "enabled_primary_sensor_count": registered,
            "ready_primary_sensor_count": ready,
            "unready_primary_sensor_count": (registered - ready),
            "any_primary_sensor_ready": (ready > 0),
            "all_primary_sensors_ready": (registered > 0 and ready == registered),
        }
    )

    sensor_snapshot.update(
        {
            "registered_sensor_count": registered,
            "ready_primary_sensor_count": ready,
        }
    )


def test_empty_readiness(
    snapshot_context,
    config,
    as_of,
):

    result = build_overview(
        snapshot_context,
        config,
        as_of,
    )

    assert result["registered_sensor_count"] == 0

    assert result["ready_primary_sensor_count"] == 0

    assert result["primary_sensor_ready_fraction"] is None

    assert result["status"] == "NO_REGISTERED_SENSORS"


def test_readiness_snapshot_age(
    snapshot_context,
    config,
    as_of,
):

    result = build_overview(
        snapshot_context,
        config,
        as_of,
    )

    assert result["snapshot_age_seconds"] == 120

    assert result["snapshot_freshness"] == "FRESH"


def test_stale_sensor_snapshot(
    snapshot_context,
    config,
    as_of,
):

    result = build_overview(
        snapshot_context,
        config,
        as_of + timedelta(seconds=1000),
    )

    assert result["status"] == ("STALE_SENSOR_SNAPSHOT")


def test_partial_sensor_readiness(
    snapshot_context,
    config,
    as_of,
):

    set_primary_sensor_counts(
        snapshot_context,
        registered=10,
        ready=7,
    )

    result = build_overview(
        snapshot_context,
        config,
        as_of,
    )

    assert result["primary_sensor_ready_fraction"] == 0.7

    assert result["unready_primary_sensor_count"] == 3


def test_all_primary_sensors_ready(
    snapshot_context,
    config,
    as_of,
):

    set_primary_sensor_counts(
        snapshot_context,
        registered=5,
        ready=5,
    )

    result = build_overview(
        snapshot_context,
        config,
        as_of,
    )

    assert result["primary_sensor_ready_fraction"] == 1.0

    assert result["all_primary_sensors_ready"]


def test_enabled_no_ready_sensors(
    snapshot_context,
    config,
    as_of,
):

    set_primary_sensor_counts(
        snapshot_context,
        registered=5,
        ready=0,
    )

    result = build_overview(
        snapshot_context,
        config,
        as_of,
    )

    assert result["primary_sensor_ready_fraction"] == 0.0


def test_source_mismatch(
    snapshot_context,
    config,
    as_of,
):

    snapshot_context["cross_snapshot"]["source_origin"] = "OTHER_SOURCE"

    with pytest.raises(DashboardIntegrityError):
        build_overview(
            snapshot_context,
            config,
            as_of,
        )


def test_registered_sensor_count_mismatch(
    snapshot_context,
    config,
    as_of,
):

    snapshot_context["sensor_snapshot"]["registered_sensor_count"] = 10

    with pytest.raises(DashboardIntegrityError):
        build_overview(
            snapshot_context,
            config,
            as_of,
        )


def test_primary_readiness_count_mismatch(
    snapshot_context,
    config,
    as_of,
):

    set_primary_sensor_counts(
        snapshot_context,
        registered=10,
        ready=5,
    )

    snapshot_context["sensor_snapshot"]["readiness"]["unready_primary_sensor_count"] = 1

    with pytest.raises(DashboardIntegrityError):
        build_overview(
            snapshot_context,
            config,
            as_of,
        )


@pytest.mark.parametrize(
    "value",
    [
        -1,
        True,
        1.5,
        "10",
    ],
)
def test_invalid_readiness_count(
    value,
):

    with pytest.raises(ValueError):
        service.validate_readiness_count(value)


def test_future_snapshot_rejected(
    snapshot_context,
    config,
    as_of,
):

    earlier = as_of - timedelta(hours=1)

    with pytest.raises(DashboardIntegrityError):
        build_overview(
            snapshot_context,
            config,
            earlier,
        )


def test_no_publication(
    monkeypatch,
    tmp_path,
    config,
    as_of,
):

    monkeypatch.setattr(
        service,
        "load_readiness_snapshot_context",
        lambda **kwargs: None,
    )

    result = service.build_dashboard_readiness(
        live_snapshot_root=tmp_path,
        source_origin="PHYSICAL_DEMO",
        config=config,
        as_of=as_of,
    )

    assert result["status"] == ("NO_PUBLISHED_SENSOR_SNAPSHOT")

    assert result["registered_sensor_count"] is None

    assert not result["snapshot_verified"]


def test_no_live_readiness_claim(
    snapshot_context,
    config,
    as_of,
):

    result = build_overview(
        snapshot_context,
        config,
        as_of,
    )

    assert result["current_sensor_readiness_verified"] is False


def test_no_production_authorization(
    snapshot_context,
    config,
    as_of,
):

    result = build_overview(
        snapshot_context,
        config,
        as_of,
    )

    assert result["production_approval"] is False

    assert result["forecasting_authorized"] is False

    assert result["automatic_warning_authorized"] is False
