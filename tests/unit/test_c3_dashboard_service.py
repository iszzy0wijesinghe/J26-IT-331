"""Unit tests for verified GeoNex C3 dashboard publications."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.api.dashboard_service import (
    DashboardConfig,
    DashboardIntegrityError,
    build_dashboard_overview,
    load_dashboard_config,
    parse_timestamp,
)
from components.c3_forecasting.model_lifecycle_manager import (
    canonical_sha256,
)


@pytest.fixture
def as_of():
    return datetime(
        2026,
        12,
        30,
        5,
        0,
        tzinfo=UTC,
    )


@pytest.fixture
def config():
    return DashboardConfig(
        policy_version="1.0.0",
        maximum_forecast_age_seconds=900,
    )


def write_verified_json(
    path,
    payload,
    checksum_field,
):
    document = {key: value for key, value in payload.items() if key != checksum_field}

    document[checksum_field] = canonical_sha256(document)

    path.write_text(
        json.dumps(
            document,
            indent=4,
        ),
        encoding="utf-8",
    )

    return document


@pytest.fixture
def publication(
    tmp_path,
    as_of,
):
    root = tmp_path / "autonomous_runs"

    run_id = "c3_cycle_physical_demo_test"

    directory = root / run_id

    directory.mkdir(parents=True)

    forecast_origin = as_of - timedelta(seconds=120)

    completed_at = forecast_origin + timedelta(seconds=10)

    cycle_path = directory / "cycle_report.json"

    timeline_path = directory / "dashboard_timeline.json"

    reference_path = root / "latest_physical_demo.json"

    cycle = write_verified_json(
        cycle_path,
        {
            "run_id": run_id,
            "source_origin": "PHYSICAL_DEMO",
            "status": ("COMPLETED_NO_ACTIVE_FORECASTS"),
            "completed_at": (completed_at.isoformat()),
            "sensor_snapshot_status": ("NO_READY_PRIMARY_SENSORS"),
            "cross_sensor_snapshot_status": ("NO_SENSOR_FEATURE_ROWS"),
            "threshold_learning_status": ("NO_REGISTERED_PRIMARY_SENSORS"),
            "lifecycle_inference_status": ("NO_COMMITTED_ACTIVE_MODELS"),
            "eligible_for_latest_publication": True,
            "production_approval": False,
            "error": None,
        },
        "cycle_report_sha256",
    )

    timeline = write_verified_json(
        timeline_path,
        {
            "source_origin": "PHYSICAL_DEMO",
            "status": "NO_ACTIVE_FORECASTS",
            "forecast_origin": (forecast_origin.isoformat()),
            "timeline_as_of": (completed_at.isoformat()),
            "timezone": "Asia/Colombo",
            "available_forecast_count": 0,
            "day_count": 0,
            "zone_count": 0,
            "available_horizons_seconds": [],
            "maximum_available_horizon_seconds": None,
            "dynamic_horizon_enabled": True,
            "production_approval": False,
        },
        "timeline_sha256",
    )

    reference = write_verified_json(
        reference_path,
        {
            "reference_version": "1.0.0",
            "source_origin": "PHYSICAL_DEMO",
            "run_id": run_id,
            "cycle_status": cycle["status"],
            "completed_at": (completed_at.isoformat()),
            "cycle_report_path": str(cycle_path.resolve()),
            "cycle_report_sha256": cycle["cycle_report_sha256"],
            "dashboard_timeline_path": str(timeline_path.resolve()),
            "dashboard_timeline_sha256": timeline["timeline_sha256"],
            "production_approval": False,
        },
        "reference_sha256",
    )

    return {
        "root": tmp_path,
        "cycle_path": cycle_path,
        "timeline_path": timeline_path,
        "reference_path": reference_path,
        "cycle": cycle,
        "timeline": timeline,
        "reference": reference,
    }


def read_overview(
    publication,
    config,
    as_of,
):
    return build_dashboard_overview(
        live_snapshot_root=publication["root"],
        source_origin="PHYSICAL_DEMO",
        config=config,
        as_of=as_of,
    )


def replace_timeline(
    publication,
    values,
):
    timeline = {
        **publication["timeline"],
        **values,
    }

    timeline = write_verified_json(
        publication["timeline_path"],
        timeline,
        "timeline_sha256",
    )

    reference = {
        **publication["reference"],
        "dashboard_timeline_sha256": timeline["timeline_sha256"],
    }

    write_verified_json(
        publication["reference_path"],
        reference,
        "reference_sha256",
    )


def test_default_configuration():
    config = load_dashboard_config()

    assert config.maximum_forecast_age_seconds == 900


@pytest.mark.parametrize(
    "value",
    [
        0,
        -1,
        True,
        2.5,
        "900",
    ],
)
def test_invalid_freshness_limit(
    value,
):
    with pytest.raises(ValidationError):
        DashboardConfig(
            policy_version="1.0.0",
            maximum_forecast_age_seconds=value,
        )


def test_missing_publication(
    tmp_path,
    config,
    as_of,
):
    report = build_dashboard_overview(
        live_snapshot_root=tmp_path,
        source_origin="PHYSICAL_DEMO",
        config=config,
        as_of=as_of,
    )

    assert report["status"] == ("NO_PUBLISHED_FORECAST_CYCLE")

    assert not report["publication_verified"]

    assert report["published_available_forecast_count"] is None


def test_empty_verified_publication(
    publication,
    config,
    as_of,
):
    report = read_overview(
        publication,
        config,
        as_of,
    )

    assert report["status"] == ("NO_ACTIVE_FORECASTS")

    assert report["publication_verified"]

    assert report["published_available_forecast_count"] == 0

    assert report["maximum_published_horizon_seconds"] is None


def test_forecast_age(
    publication,
    config,
    as_of,
):
    report = read_overview(
        publication,
        config,
        as_of,
    )

    assert report["forecast_age_seconds"] == 120

    assert report["forecast_freshness"] == "FRESH"


def test_stale_publication(
    publication,
    config,
    as_of,
):
    report = read_overview(
        publication,
        config,
        as_of + timedelta(seconds=1000),
    )

    assert report["status"] == ("STALE_PUBLICATION")

    assert report["forecast_freshness"] == "STALE"


def test_dynamic_longer_horizon(
    publication,
    config,
    as_of,
):
    replace_timeline(
        publication,
        {
            "status": "AVAILABLE",
            "available_forecast_count": 3,
            "day_count": 3,
            "zone_count": 1,
            "available_horizons_seconds": [
                172800,
                1800,
                3600,
            ],
            "maximum_available_horizon_seconds": (172800),
        },
    )

    report = read_overview(
        publication,
        config,
        as_of,
    )

    assert report["published_horizons_seconds"] == [
        1800,
        3600,
        172800,
    ]

    assert report["maximum_published_horizon_seconds"] == 172800

    assert report["status"] == ("FORECAST_PUBLICATION_AVAILABLE")


def test_readiness_status_preserved(
    publication,
    config,
    as_of,
):
    report = read_overview(
        publication,
        config,
        as_of,
    )

    assert report["sensor_snapshot_status"] == "NO_READY_PRIMARY_SENSORS"

    assert report["lifecycle_inference_status"] == "NO_COMMITTED_ACTIVE_MODELS"


def test_tampered_reference(
    publication,
    config,
    as_of,
):
    reference = {
        **publication["reference"],
        "run_id": "modified_run",
    }

    publication["reference_path"].write_text(
        json.dumps(reference),
        encoding="utf-8",
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_tampered_timeline(
    publication,
    config,
    as_of,
):
    timeline = {
        **publication["timeline"],
        "available_forecast_count": 999,
    }

    publication["timeline_path"].write_text(
        json.dumps(timeline),
        encoding="utf-8",
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_reference_checksum_mismatch(
    publication,
    config,
    as_of,
):
    write_verified_json(
        publication["timeline_path"],
        {
            **publication["timeline"],
            "timezone": "UTC",
        },
        "timeline_sha256",
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_missing_referenced_timeline(
    publication,
    config,
    as_of,
):
    publication["timeline_path"].unlink()

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_outside_report_path(
    publication,
    config,
    as_of,
):
    reference = {
        **publication["reference"],
        "dashboard_timeline_path": str(publication["root"] / "outside.json"),
    }

    write_verified_json(
        publication["reference_path"],
        reference,
        "reference_sha256",
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_source_mismatch(
    publication,
    config,
    as_of,
):
    replace_timeline(
        publication,
        {
            "source_origin": ("OTHER_SOURCE"),
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_future_forecast_origin(
    publication,
    config,
    as_of,
):
    replace_timeline(
        publication,
        {
            "forecast_origin": (as_of + timedelta(hours=1)).isoformat(),
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_invalid_horizon(
    publication,
    config,
    as_of,
):
    replace_timeline(
        publication,
        {
            "available_forecast_count": 1,
            "available_horizons_seconds": [
                -3600,
            ],
            "maximum_available_horizon_seconds": (-3600),
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_maximum_horizon_mismatch(
    publication,
    config,
    as_of,
):
    replace_timeline(
        publication,
        {
            "available_forecast_count": 1,
            "available_horizons_seconds": [
                3600,
            ],
            "maximum_available_horizon_seconds": (86400),
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_overview(
            publication,
            config,
            as_of,
        )


def test_naive_timestamp_rejected():
    with pytest.raises(
        ValueError,
        match="timezone-aware",
    ):
        parse_timestamp("2026-12-30T05:00:00")


def test_no_current_validity_claim(
    publication,
    config,
    as_of,
):
    report = read_overview(
        publication,
        config,
        as_of,
    )

    assert report["current_forecast_validity_verified"] is False


def test_no_production_approval(
    publication,
    config,
    as_of,
):
    report = read_overview(
        publication,
        config,
        as_of,
    )

    assert report["production_approval"] is False

    assert report["automatic_warning_authorized"] is False


def test_no_local_file_paths_exposed(
    publication,
    config,
    as_of,
):
    report = read_overview(
        publication,
        config,
        as_of,
    )

    assert "cycle_report_path" not in report

    assert "dashboard_timeline_path" not in report
