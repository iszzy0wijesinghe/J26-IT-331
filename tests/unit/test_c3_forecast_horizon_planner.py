"""Tests for dynamic C3 forecasting horizon planning."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.forecast_horizon_planner import (
    CapabilityReport,
    build_forecast_horizon_plan,
    load_capability_report,
)


def make_sensor(
    sensor_id,
    *,
    zone_id="ZONE-A",
    qualified=(1800, 3600, 10800, 21600, 43200, 86400),
    unavailable=(),
):
    horizons = sorted(set(qualified) | set(unavailable))

    return {
        "source_origin": "EXTERNAL",
        "zone_id": zone_id,
        "sensor_instance_id": sensor_id,
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "dataset_version": "research-v1",
        "feature_version": "features-v1",
        "registry_version": "registry-v1",
        "calibration_version": "calibration-v1",
        "cross_sensor_version": None,
        "evaluated_horizons_seconds": horizons,
        "qualified_research_horizons_seconds": list(qualified),
        "unavailable_horizons_seconds": list(unavailable),
        "longest_qualified_horizon_seconds": (max(qualified) if qualified else None),
        "horizon_results": [
            {
                "horizon_seconds": horizon,
                "status": ("RESEARCH_QUALIFIED" if horizon in qualified else "UNAVAILABLE"),
                "selected_method": ("PERSISTENCE" if horizon in qualified else None),
                "selected_model_id": ("persistence-v1" if horizon in qualified else None),
                "production_approval": False,
            }
            for horizon in horizons
        ],
        "operationally_supported_horizons": [],
        "production_approval": False,
    }


def make_report(sensors):
    total_groups = sum(len(sensor["horizon_results"]) for sensor in sensors)

    qualified_groups = sum(len(sensor["qualified_research_horizons_seconds"]) for sensor in sensors)

    return {
        "report_version": "1.0.0",
        "assessment_context": "RETROSPECTIVE",
        "split_sha256": "a" * 64,
        "total_sensor_groups": len(sensors),
        "total_groups": total_groups,
        "qualified_groups": qualified_groups,
        "unavailable_groups": (total_groups - qualified_groups),
        "sensors": sensors,
        "production_approval": False,
    }


@pytest.fixture
def report():
    return CapabilityReport.model_validate(
        make_report(
            [
                make_sensor("SM-A1"),
                make_sensor("SM-A2"),
            ]
        )
    )


@pytest.fixture
def origin():
    return datetime(
        2021,
        12,
        15,
        8,
        0,
        tzinfo=UTC,
    )


@pytest.fixture
def arguments(
    report,
    origin,
):
    return {
        "report": report,
        "zone_id": "ZONE-A",
        "required_sensors": [
            "SM-A1",
            "SM-A2",
        ],
        "forecast_origin": origin,
    }


def test_automatic_forecast_horizons(
    arguments,
):
    plan = build_forecast_horizon_plan(**arguments)

    assert plan.status == "READY"

    assert plan.planned_duration_seconds == (86400)

    assert len(plan.points) == 6


def test_exact_qualified_points(
    arguments,
):
    plan = build_forecast_horizon_plan(**arguments)

    assert [point.horizon_seconds for point in plan.points] == [
        1800,
        3600,
        10800,
        21600,
        43200,
        86400,
    ]


def test_future_timestamp_calculation(
    arguments,
    origin,
):
    plan = build_forecast_horizon_plan(**arguments)

    assert plan.points[0].target_at == (origin + timedelta(minutes=30))

    assert plan.points[-1].target_at == (origin + timedelta(days=1))


def test_requested_shorter_duration(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=21600,
    )

    assert plan.status == "READY"

    assert plan.planned_duration_seconds == (21600)


def test_requested_month_is_partial(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=2592000,
    )

    assert plan.status == "PARTIAL"

    assert plan.planned_duration_seconds == (86400)

    assert plan.requested_endpoint_supported is False


def test_requested_year_is_partial(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=31536000,
    )

    assert plan.status == "PARTIAL"

    assert plan.planned_duration_seconds == (86400)


def test_unqualified_endpoint_is_not_invented(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=7200,
    )

    assert plan.status == "PARTIAL"

    assert plan.planned_duration_seconds == (3600)

    assert 7200 not in [point.horizon_seconds for point in plan.points]


def test_duration_below_first_horizon(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=300,
    )

    assert plan.status == "UNAVAILABLE"

    assert plan.points == []


def test_minute_resolution_is_unavailable(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=86400,
        requested_step_seconds=60,
    )

    assert plan.status == "UNAVAILABLE"

    assert plan.points == []


def test_fixed_half_hour_grid_stops_at_gap(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=86400,
        requested_step_seconds=1800,
    )

    assert plan.status == "PARTIAL"

    assert [point.horizon_seconds for point in plan.points] == [
        1800,
        3600,
    ]


def test_valid_fixed_step_schedule(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_duration_seconds=3600,
        requested_step_seconds=1800,
    )

    assert plan.status == "READY"

    assert len(plan.points) == 2


def test_automatic_fixed_step_grid_is_partial(
    arguments,
):
    plan = build_forecast_horizon_plan(
        **arguments,
        requested_step_seconds=1800,
    )

    assert plan.status == "PARTIAL"

    assert plan.planned_duration_seconds == (3600)


def test_common_horizons_between_sensors(
    arguments,
):
    arguments["report"] = CapabilityReport.model_validate(
        make_report(
            [
                make_sensor("SM-A1"),
                make_sensor(
                    "SM-A2",
                    qualified=(
                        1800,
                        3600,
                        10800,
                    ),
                ),
            ]
        )
    )

    plan = build_forecast_horizon_plan(**arguments)

    assert plan.longest_common_horizon_seconds == (10800)

    assert len(plan.points) == 3


def test_one_sensor_without_qualified_horizons(
    arguments,
):
    arguments["report"] = CapabilityReport.model_validate(
        make_report(
            [
                make_sensor("SM-A1"),
                make_sensor(
                    "SM-A2",
                    qualified=(),
                    unavailable=(
                        1800,
                        3600,
                    ),
                ),
            ]
        )
    )

    plan = build_forecast_horizon_plan(**arguments)

    assert plan.status == "UNAVAILABLE"

    assert "no_common_qualified_horizons" in plan.reasons


def test_missing_required_sensor(arguments):
    arguments["required_sensors"].append("SM-A3")

    plan = build_forecast_horizon_plan(**arguments)

    assert plan.status == "UNAVAILABLE"

    assert plan.missing_sensors == ["SM-A3"]


def test_unknown_zone(arguments):
    arguments["zone_id"] = "ZONE-B"

    plan = build_forecast_horizon_plan(**arguments)

    assert plan.status == "UNAVAILABLE"


def test_sensor_zone_separation(arguments):
    arguments["report"] = CapabilityReport.model_validate(
        make_report(
            [
                make_sensor("SM-A1"),
                make_sensor(
                    "SM-A2",
                    zone_id="ZONE-B",
                ),
            ]
        )
    )

    plan = build_forecast_horizon_plan(**arguments)

    assert plan.missing_sensors == ["SM-A2"]


def test_duplicate_required_sensor(
    arguments,
):
    arguments["required_sensors"] = [
        "SM-A1",
        "SM-A1",
    ]

    with pytest.raises(
        ValueError,
        match="Duplicate required",
    ):
        build_forecast_horizon_plan(**arguments)


def test_empty_sensor_selection(arguments):
    arguments["required_sensors"] = []

    with pytest.raises(
        ValueError,
        match="At least one required sensor",
    ):
        build_forecast_horizon_plan(**arguments)


def test_ambiguous_capability_records(
    arguments,
):
    arguments["report"] = CapabilityReport.model_validate(
        make_report(
            [
                make_sensor("SM-A1"),
                make_sensor("SM-A1"),
                make_sensor("SM-A2"),
            ]
        )
    )

    with pytest.raises(
        ValueError,
        match="Ambiguous capability",
    ):
        build_forecast_horizon_plan(**arguments)


@pytest.mark.parametrize(
    "invalid_duration",
    [
        0,
        -1,
        True,
        1.5,
    ],
)
def test_invalid_duration(
    arguments,
    invalid_duration,
):
    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        build_forecast_horizon_plan(
            **arguments,
            requested_duration_seconds=(invalid_duration),
        )


def test_invalid_step(arguments):
    with pytest.raises(
        ValueError,
        match="positive integer",
    ):
        build_forecast_horizon_plan(
            **arguments,
            requested_step_seconds=0,
        )


def test_naive_forecast_origin(arguments):
    arguments["forecast_origin"] = datetime(2021, 12, 15)

    with pytest.raises(
        ValueError,
        match="timezone-aware",
    ):
        build_forecast_horizon_plan(**arguments)


def test_selected_model_identity(
    arguments,
):
    plan = build_forecast_horizon_plan(**arguments)

    forecast = plan.points[0].sensor_forecasts[0]

    assert forecast.method == "PERSISTENCE"

    assert forecast.model_id == ("persistence-v1")


def test_every_required_sensor_has_a_point(
    arguments,
):
    plan = build_forecast_horizon_plan(**arguments)

    for point in plan.points:
        assert len(point.sensor_forecasts) == 2


def test_production_approval_remains_false(
    arguments,
):
    plan = build_forecast_horizon_plan(**arguments)

    assert plan.production_approval is False

    assert plan.assessment_context == ("RETROSPECTIVE")


def test_invalid_capability_summary():
    sensor = make_sensor("SM-A1")

    sensor["qualified_research_horizons_seconds"] = [60, 1800]

    with pytest.raises(
        ValidationError,
        match="Qualified horizon summary mismatch",
    ):
        CapabilityReport.model_validate(make_report([sensor]))


def test_operational_horizons_rejected():
    sensor = make_sensor("SM-A1")

    sensor["operationally_supported_horizons"] = [1800]

    with pytest.raises(
        ValidationError,
        match="operationally approved",
    ):
        CapabilityReport.model_validate(make_report([sensor]))


def test_inconsistent_report_count():
    data = make_report([make_sensor("SM-A1")])

    data["qualified_groups"] = 500

    with pytest.raises(
        ValidationError,
        match="Qualified group count mismatch",
    ):
        CapabilityReport.model_validate(data)


def test_qualified_model_identity_required():
    sensor = make_sensor("SM-A1")

    sensor["horizon_results"][0]["selected_model_id"] = None

    with pytest.raises(
        ValidationError,
        match="model identity",
    ):
        CapabilityReport.model_validate(make_report([sensor]))


def test_load_capability_report(tmp_path):
    data = make_report([make_sensor("SM-A1")])

    path = tmp_path / "capabilities.json"

    path.write_text(
        json.dumps(data),
        encoding="utf-8",
    )

    loaded = load_capability_report(path)

    assert loaded.total_groups == 6


def test_serializable_plan(arguments):
    plan = build_forecast_horizon_plan(**arguments)

    content = json.loads(plan.model_dump_json())

    assert content["status"] == "READY"

    assert content["split_sha256"] == ("a" * 64)
