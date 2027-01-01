"""Tests for the current GeoNex C3 dashboard forecasting timeline."""

from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from components.c3_forecasting.api import (
    dashboard_timeline_service as service,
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
def origin(
    as_of,
):

    return as_of - timedelta(seconds=120)


def make_point(
    *,
    origin,
    horizon=3600,
    kind="ENVIRONMENTAL",
    zone="ZONE-01",
    slot="slot-01",
):

    timezone = ZoneInfo("Asia/Colombo")

    target_at = origin + timedelta(seconds=horizon)

    local_target = target_at.astimezone(timezone)

    point = {
        "kind": kind,
        "role": "ACTIVE",
        "slot_id": slot,
        "candidate_id": "candidate-01",
        "zone_id": zone,
        "sensor_instance_id": ("SM-01" if kind == "ENVIRONMENTAL" else None),
        "forecast_origin": origin.isoformat(),
        "target_at": target_at.isoformat(),
        "local_target_at": (local_target.isoformat()),
        "target_local_date": (local_target.date().isoformat()),
        "horizon_seconds": horizon,
        "predicted_value": (0.35 if kind == "ENVIRONMENTAL" else None),
        "canonical_unit": ("fraction" if kind == "ENVIRONMENTAL" else None),
        "family": ("soil_moisture" if kind == "ENVIRONMENTAL" else None),
        "landslide_development_score": (0.42 if kind == "LANDSLIDE" else None),
        "original_forecast": {
            "private_example_field": "not exposed",
        },
        "risk_classification_available": False,
        "production_approval": False,
    }

    if kind == "LANDSLIDE":
        point["field_probability_verified"] = False

    point["timeline_point_sha256"] = canonical_sha256(point)

    return point


def make_publication(
    *,
    origin,
    points,
):

    published_at = origin + timedelta(seconds=5)

    days = service.group_forecasts_by_date(points)

    horizons = sorted({point["horizon_seconds"] for point in points})

    timeline = {
        "timeline_version": ("autonomous-dashboard-timeline-1.0.0"),
        "source_origin": "PHYSICAL_DEMO",
        "status": ("ACTIVE_DEVELOPMENT_TIMELINE_AVAILABLE" if points else "NO_ACTIVE_FORECASTS"),
        "forecast_origin": origin.isoformat(),
        "timeline_as_of": (published_at.isoformat()),
        "timezone": "Asia/Colombo",
        "input_active_forecast_count": len(points),
        "available_forecast_count": len(points),
        "expired_forecast_count": 0,
        "zone_count": len({point["zone_id"] for point in points}),
        "day_count": len(days),
        "available_horizons_seconds": horizons,
        "maximum_available_horizon_seconds": (max(horizons) if horizons else None),
        "zone_capabilities": (service.build_zone_capabilities(points)),
        "days": days,
        "challenger_forecasts_included": False,
        "dynamic_horizon_enabled": True,
        "continuous_coverage_verified": False,
        "interpolation_performed": False,
        "extrapolation_performed": False,
        "threshold_comparisons_performed": False,
        "uncertainty_calibration_performed": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    timeline["timeline_sha256"] = canonical_sha256(timeline)

    reference = {
        "run_id": "timeline-test-run",
        "completed_at": (published_at.isoformat()),
    }

    return reference, {}, timeline


def execute_timeline(
    *,
    monkeypatch,
    tmp_path,
    config,
    as_of,
    publication,
):

    monkeypatch.setattr(
        service,
        "load_verified_dashboard_publication",
        lambda **kwargs: publication,
    )

    return service.build_current_dashboard_timeline(
        live_snapshot_root=tmp_path,
        source_origin="PHYSICAL_DEMO",
        config=config,
        as_of=as_of,
    )


def test_no_publication(
    monkeypatch,
    tmp_path,
    config,
    as_of,
):

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=None,
    )

    assert result["status"] == ("NO_PUBLISHED_FORECAST_CYCLE")

    assert result["days"] == []

    assert result["published_forecast_count"] is None


def test_empty_publication(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[],
        ),
    )

    assert result["status"] == ("NO_ACTIVE_FORECASTS")

    assert result["available_forecast_count"] == 0

    assert result["publication_verified"]


def test_environmental_prediction(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    point = make_point(
        origin=origin,
    )

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[point],
        ),
    )

    forecast = result["days"][0]["forecast_points"][0]

    assert forecast["predicted_value"] == 0.35

    assert forecast["canonical_unit"] == "fraction"

    assert forecast["family"] == "soil_moisture"

    assert result["environmental_forecast_count"] == 1


def test_landslide_development_score(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    point = make_point(
        origin=origin,
        kind="LANDSLIDE",
    )

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[point],
        ),
    )

    forecast = result["days"][0]["forecast_points"][0]

    assert forecast["landslide_development_score"] == 0.42

    assert not forecast["field_probability_verified"]

    assert result["days"][0]["daily_landslide_probability"] is None


def test_expired_target_excluded(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    points = [
        make_point(
            origin=origin,
            horizon=60,
            slot="expired-slot",
        ),
        make_point(
            origin=origin,
            horizon=3600,
            slot="future-slot",
        ),
    ]

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=points,
        ),
    )

    assert result["published_forecast_count"] == 2

    assert result["available_forecast_count"] == 1

    assert result["expired_since_publication_count"] == 1

    assert result["available_horizons_seconds"] == [3600]


def test_all_targets_expired(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    point = make_point(
        origin=origin,
        horizon=60,
    )

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[point],
        ),
    )

    assert result["status"] == ("ALL_PUBLISHED_TARGETS_EXPIRED")

    assert result["days"] == []


def test_stale_forecast_suppressed(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    point = make_point(
        origin=origin,
        horizon=3600,
    )

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=(as_of + timedelta(seconds=1000)),
        publication=make_publication(
            origin=origin,
            points=[point],
        ),
    )

    assert result["status"] == ("STALE_PUBLICATION")

    assert result["suppressed_stale_forecast_count"] == 1

    assert result["available_forecast_count"] == 0


def test_dynamic_longer_horizon(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    point = make_point(
        origin=origin,
        horizon=259200,
    )

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[point],
        ),
    )

    assert result["maximum_available_horizon_seconds"] == 259200

    assert result["maximum_remaining_seconds"] == 259080


def test_zone_specific_horizons(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    points = [
        make_point(
            origin=origin,
            horizon=3600,
            zone="ZONE-01",
            slot="slot-01",
        ),
        make_point(
            origin=origin,
            horizon=86400,
            zone="ZONE-02",
            slot="slot-02",
        ),
    ]

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=points,
        ),
    )

    assert result["zone_count"] == 2

    capabilities = result["zone_capabilities"]

    assert capabilities[0]["targets"][0]["maximum_available_horizon_seconds"] == 3600

    assert capabilities[1]["targets"][0]["maximum_available_horizon_seconds"] == 86400


def test_tampered_point_rejected(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    point = make_point(
        origin=origin,
    )

    point["predicted_value"] = 0.99

    with pytest.raises(DashboardIntegrityError):
        execute_timeline(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            config=config,
            as_of=as_of,
            publication=make_publication(
                origin=origin,
                points=[point],
            ),
        )


def test_duplicate_slot_rejected(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    points = [
        make_point(
            origin=origin,
            horizon=3600,
            slot="duplicate-slot",
        ),
        make_point(
            origin=origin,
            horizon=7200,
            slot="duplicate-slot",
        ),
    ]

    with pytest.raises(DashboardIntegrityError):
        execute_timeline(
            monkeypatch=monkeypatch,
            tmp_path=tmp_path,
            config=config,
            as_of=as_of,
            publication=make_publication(
                origin=origin,
                points=points,
            ),
        )


def test_original_forecast_not_exposed(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[
                make_point(
                    origin=origin,
                ),
            ],
        ),
    )

    point = result["days"][0]["forecast_points"][0]

    assert "original_forecast" not in point


def test_uncertainty_not_fabricated(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[
                make_point(
                    origin=origin,
                ),
            ],
        ),
    )

    point = result["days"][0]["forecast_points"][0]

    assert point["uncertainty_interval"] is None

    assert not point["uncertainty_available"]

    assert point["threshold_comparison"] is None


def test_no_production_authorization(
    monkeypatch,
    tmp_path,
    config,
    as_of,
    origin,
):

    result = execute_timeline(
        monkeypatch=monkeypatch,
        tmp_path=tmp_path,
        config=config,
        as_of=as_of,
        publication=make_publication(
            origin=origin,
            points=[],
        ),
    )

    assert result["production_approval"] is False

    assert result["automatic_warning_authorized"] is False
