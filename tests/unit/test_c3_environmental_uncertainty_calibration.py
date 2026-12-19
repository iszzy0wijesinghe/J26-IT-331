"""Unit tests for C3 research uncertainty calibration."""

import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.environmental_uncertainty_calibration import (
    absolute_forecast_error,
    build_prediction_interval,
    build_uncertainty_report,
    determine_test_boundary,
    estimate_interval_radius,
    load_calibration_context,
    parse_datetime,
    validate_requested_coverage,
)

SELECTION_SHA = "a" * 64

TEST_BOUNDARY = datetime(
    2022,
    3,
    5,
    tzinfo=UTC,
)

AS_OF = TEST_BOUNDARY + timedelta(days=365)


def make_capability(
    status="MEETS_RESEARCH_TEST_SCREEN",
):
    """Create a research capability test fixture."""

    return {
        "selection_report_sha256": SELECTION_SHA,
        "source_test_report_sha256": "b" * 64,
        "sensors": [
            {
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "horizons": [
                    {
                        "horizon_seconds": 3600,
                        "selected_model": "persistence",
                        "selected_strategy": "BASELINE",
                        "test_status": status,
                    }
                ],
            }
        ],
    }


def make_record(
    index=1,
    error=0.01,
):
    """Create a separate, reconciled calibration record."""

    origin = TEST_BOUNDARY + timedelta(hours=index * 2)

    target = origin + timedelta(hours=1)

    return {
        "partition": "CALIBRATION",
        "data_purpose": "RESEARCH",
        "selection_report_sha256": SELECTION_SHA,
        "zone_id": "ZONE-A",
        "sensor_instance_id": "SM-01",
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "horizon_seconds": 3600,
        "selected_strategy": "BASELINE",
        "selected_model": "persistence",
        "forecast_id": f"forecast-{index}",
        "actual_observation_id": f"observation-{index}",
        "forecast_origin": origin.isoformat(),
        "forecast_issued_at": origin.isoformat(),
        "target_at": target.isoformat(),
        "actual_observed_at": target.isoformat(),
        "actual_available_at": (target + timedelta(minutes=1)).isoformat(),
        "actual_verified": True,
        "actual_is_estimated": False,
        "actual_value": 0.40,
        "predicted_value": 0.40 + error,
    }


def build(records, capability=None, **kwargs):
    """Construct a test uncertainty report."""

    if capability is None:
        capability = make_capability()

    return build_uncertainty_report(
        capability,
        records,
        test_boundary=kwargs.get(
            "test_boundary",
            TEST_BOUNDARY,
        ),
        as_of=kwargs.get(
            "as_of",
            AS_OF,
        ),
        requested_coverage=kwargs.get(
            "requested_coverage",
            0.90,
        ),
        minimum_examples=kwargs.get(
            "minimum_examples",
            30,
        ),
    )


def test_absolute_forecast_error():
    result = absolute_forecast_error(
        0.40,
        0.45,
    )

    assert result == pytest.approx(0.05)


def test_negative_forecast_error():
    result = absolute_forecast_error(
        0.45,
        0.40,
    )

    assert result == pytest.approx(0.05)


def test_perfect_prediction():
    assert (
        absolute_forecast_error(
            0.40,
            0.40,
        )
        == 0.0
    )


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        True,
        "0.40",
        None,
    ],
)
def test_invalid_numeric_value(value):
    with pytest.raises(ValueError):
        absolute_forecast_error(
            0.40,
            value,
        )


@pytest.mark.parametrize(
    "coverage",
    [
        0.0,
        1.0,
        -0.5,
        1.1,
        True,
    ],
)
def test_invalid_requested_coverage(coverage):
    with pytest.raises(ValueError):
        validate_requested_coverage(coverage)


def test_interval_radius_order_statistic():
    errors = [float(value) for value in range(1, 101)]

    result = estimate_interval_radius(
        errors,
        requested_coverage=0.90,
        minimum_examples=30,
    )

    assert result == 91.0


def test_insufficient_interval_samples():
    result = estimate_interval_radius(
        [0.01, 0.02],
        requested_coverage=0.90,
        minimum_examples=30,
    )

    assert result is None


def test_insufficient_quantile_support():
    result = estimate_interval_radius(
        [0.01, 0.02, 0.03],
        requested_coverage=0.99,
        minimum_examples=3,
    )

    assert result is None


def test_negative_residual_rejected():
    with pytest.raises(
        ValueError,
        match="cannot be negative",
    ):
        estimate_interval_radius(
            [-1.0, 1.0],
            requested_coverage=0.50,
            minimum_examples=2,
        )


def test_empty_calibration_report():
    report = build([])

    assert report["total_groups"] == 1

    assert report["total_calibration_examples"] == 0

    assert report["estimated_radius_groups"] == 0

    assert report["no_calibration_data_groups"] == 1

    group = report["groups"][0]

    assert group["calibration_status"] == ("NO_CALIBRATION_DATA")

    assert group["interval_radius"] is None


def test_insufficient_calibration_evidence():
    report = build(
        [
            make_record(1),
            make_record(2),
        ]
    )

    group = report["groups"][0]

    assert group["calibration_examples"] == 2

    assert group["calibration_status"] == ("INSUFFICIENT_CALIBRATION_DATA")

    assert group["interval_available"] is False


def test_successful_radius_estimation():
    records = [make_record(index, error=0.01) for index in range(1, 41)]

    report = build(records)

    assert report["estimated_radius_groups"] == 1

    group = report["groups"][0]

    assert group["interval_radius"] == pytest.approx(0.01)

    assert group["interval_available"] is True

    assert group["calibration_status"] == ("RADIUS_ESTIMATED_AWAITING_VERIFICATION")

    assert group["coverage_verified"] is False


def test_calibration_mae():
    report = build(
        [
            make_record(1, error=0.01),
            make_record(2, error=0.03),
        ]
    )

    assert report["groups"][0]["calibration_mae"] == pytest.approx(0.02)


def test_blocked_model_without_data():
    capability = make_capability(status="REVIEW_REQUIRED")

    report = build(
        [],
        capability=capability,
    )

    assert report["blocked_groups"] == 1

    assert report["groups"][0]["calibration_status"] == "BLOCKED_BY_RESEARCH_SCREEN"


def test_blocked_model_rejects_calibration():
    capability = make_capability(status="REVIEW_REQUIRED")

    with pytest.raises(
        ValueError,
        match="has not passed",
    ):
        build(
            [make_record()],
            capability=capability,
        )


@pytest.mark.parametrize(
    "partition",
    [
        "TRAIN",
        "VALIDATION",
        "TEST",
    ],
)
def test_other_partitions_rejected(partition):
    record = make_record()

    record["partition"] = partition

    with pytest.raises(
        ValueError,
        match="Only separate CALIBRATION",
    ):
        build([record])


def test_test_overlap_rejected():
    record = make_record()

    record["forecast_origin"] = TEST_BOUNDARY.isoformat()

    with pytest.raises(
        ValueError,
        match="overlaps previous test",
    ):
        build([record])


def test_forecast_issued_after_target_rejected():
    record = make_record()

    record["forecast_issued_at"] = record["target_at"]

    with pytest.raises(
        ValueError,
        match="issuance timestamp",
    ):
        build([record])


def test_future_actual_evidence_rejected():
    record = make_record()

    with pytest.raises(
        ValueError,
        match="Future actual evidence",
    ):
        build(
            [record],
            as_of=TEST_BOUNDARY + timedelta(hours=2),
        )


def test_unverified_actual_rejected():
    record = make_record()

    record["actual_verified"] = False

    with pytest.raises(
        ValueError,
        match="not verified",
    ):
        build([record])


def test_estimated_actual_rejected():
    record = make_record()

    record["actual_is_estimated"] = True

    with pytest.raises(
        ValueError,
        match="Estimated actual",
    ):
        build([record])


def test_model_mismatch_rejected():
    record = make_record()

    record["selected_model"] = "random_forest"

    with pytest.raises(
        ValueError,
        match="model mismatch",
    ):
        build([record])


def test_strategy_mismatch_rejected():
    record = make_record()

    record["selected_strategy"] = "ML"

    with pytest.raises(
        ValueError,
        match="strategy mismatch",
    ):
        build([record])


def test_unit_mismatch_rejected():
    record = make_record()

    record["canonical_unit"] = "percent"

    with pytest.raises(
        ValueError,
        match="unit mismatch",
    ):
        build([record])


def test_selection_identity_mismatch():
    record = make_record()

    record["selection_report_sha256"] = "wrong"

    with pytest.raises(
        ValueError,
        match="selection identity mismatch",
    ):
        build([record])


def test_unknown_sensor_rejected():
    record = make_record()

    record["sensor_instance_id"] = "UNKNOWN"

    with pytest.raises(
        ValueError,
        match="Unknown calibration group",
    ):
        build([record])


def test_duplicate_forecast_rejected():
    record = make_record()

    with pytest.raises(
        ValueError,
        match="Duplicate calibration forecast",
    ):
        build([record, record])


def test_duplicate_origin_rejected():
    first = make_record(1)

    second = dict(first)

    second["forecast_id"] = "another-forecast"

    with pytest.raises(
        ValueError,
        match="Duplicate calibration origin",
    ):
        build([first, second])


def test_repeated_actual_target_rejected():
    first = make_record(1)

    second = make_record(2)

    second["actual_observation_id"] = first["actual_observation_id"]

    with pytest.raises(
        ValueError,
        match="Repeated actual",
    ):
        build([first, second])


def test_actual_alignment_rejected():
    record = make_record()

    target = parse_datetime(record["target_at"])

    record["actual_observed_at"] = (target + timedelta(seconds=1)).isoformat()

    with pytest.raises(
        ValueError,
        match="not target-aligned",
    ):
        build([record])


def test_incorrect_horizon_rejected():
    record = make_record()

    target = parse_datetime(record["target_at"])

    record["target_at"] = (target + timedelta(hours=1)).isoformat()

    with pytest.raises(
        ValueError,
        match="horizon mismatch",
    ):
        build([record])


def test_invalid_availability_rejected():
    record = make_record()

    target = parse_datetime(record["target_at"])

    record["actual_available_at"] = (target - timedelta(minutes=1)).isoformat()

    with pytest.raises(
        ValueError,
        match="availability timestamp",
    ):
        build([record])


def test_naive_timestamp_rejected():
    with pytest.raises(
        ValueError,
        match="Timezone-aware",
    ):
        parse_datetime(datetime(2022, 1, 1))


def test_sensor_groups_separated():
    capability = make_capability()

    second_sensor = {
        **capability["sensors"][0],
        "sensor_instance_id": "SM-02",
    }

    capability["sensors"].append(second_sensor)

    first = make_record(1, error=0.01)

    second = make_record(2, error=0.05)

    second["sensor_instance_id"] = "SM-02"

    report = build(
        [first, second],
        capability=capability,
    )

    groups = report["groups"]

    assert len(groups) == 2

    assert groups[0]["calibration_mae"] == pytest.approx(0.01)

    assert groups[1]["calibration_mae"] == pytest.approx(0.05)


def test_prediction_interval():
    group = {
        "interval_available": True,
        "interval_radius": 0.025,
        "requested_coverage": 0.90,
    }

    interval = build_prediction_interval(
        0.38,
        group,
    )

    assert interval["lower_bound"] == pytest.approx(0.355)

    assert interval["upper_bound"] == pytest.approx(0.405)

    assert interval["coverage_verified"] is False


def test_missing_prediction_interval():
    group = {
        "interval_available": False,
        "interval_radius": None,
    }

    interval = build_prediction_interval(
        0.38,
        group,
    )

    assert interval["lower_bound"] is None

    assert interval["upper_bound"] is None

    assert interval["interval_available"] is False


def test_interval_is_not_silently_clipped():
    interval = build_prediction_interval(
        0.01,
        {
            "interval_available": True,
            "interval_radius": 0.05,
            "requested_coverage": 0.90,
        },
    )

    assert interval["lower_bound"] == pytest.approx(-0.04)


def test_no_independent_coverage_claim():
    report = build([make_record(index) for index in range(1, 41)])

    assert report["nominal_coverage_guaranteed"] is False

    assert report["uncertainty_calibrated"] is False

    assert report["independent_interval_evaluation_completed"] is False

    assert report["independent_test_errors_used_for_calibration"] is False

    assert report["production_approval"] is False


def make_test_record(
    origin,
    target,
    available,
):
    return {
        "partition": "TEST",
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "actual_available_at": available.isoformat(),
    }


def test_independent_test_boundary():
    origin = TEST_BOUNDARY

    first = make_test_record(
        origin,
        origin + timedelta(hours=1),
        origin + timedelta(hours=2),
    )

    second = make_test_record(
        origin,
        origin + timedelta(hours=3),
        origin + timedelta(hours=4),
    )

    boundary = determine_test_boundary(
        [first, second],
        expected_count=2,
    )

    assert boundary == origin + timedelta(hours=4)


def test_independent_test_count_mismatch():
    origin = TEST_BOUNDARY

    record = make_test_record(
        origin,
        origin + timedelta(hours=1),
        origin + timedelta(hours=2),
    )

    with pytest.raises(
        ValueError,
        match="count mismatch",
    ):
        determine_test_boundary(
            [record],
            expected_count=2,
        )


def test_non_test_boundary_evidence_rejected():
    origin = TEST_BOUNDARY

    record = make_test_record(
        origin,
        origin + timedelta(hours=1),
        origin + timedelta(hours=2),
    )

    record["partition"] = "VALIDATION"

    with pytest.raises(
        ValueError,
        match="Expected independent TEST",
    ):
        determine_test_boundary(
            [record],
            expected_count=1,
        )


def test_as_of_before_test_boundary():
    with pytest.raises(
        ValueError,
        match="precedes test boundary",
    ):
        build(
            [],
            as_of=(TEST_BOUNDARY - timedelta(days=1)),
        )


def test_modified_capability_report_rejected(
    tmp_path,
):
    capability_path = tmp_path / "capability.json"

    capability_path.write_text(
        json.dumps(make_capability()),
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="Capability report checksum mismatch",
    ):
        load_calibration_context(
            capability_path=capability_path,
            capability_sha256="invalid-checksum",
            test_report_path=tmp_path / "test.json",
            test_report_sha256="b" * 64,
        )
