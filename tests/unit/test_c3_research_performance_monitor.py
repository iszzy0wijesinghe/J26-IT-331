"""Tests for GeoNex C3 research performance monitoring."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.research_forecast_reconciliation import (
    finalize_reconciliation,
)
from components.c3_forecasting.research_identity import (
    fingerprint,
)
from components.c3_forecasting.research_performance_monitor import (
    PerformancePolicy,
    build_performance_report,
)

BASE_TIME = datetime(
    2021,
    12,
    15,
    8,
    tzinfo=UTC,
)

AS_OF = BASE_TIME + timedelta(days=30)


def make_record(
    index,
    *,
    predicted=0.28,
    actual=0.282,
    status="RECONCILED",
    horizon_seconds=3600,
    sensor_id="SM-A1",
    zone_id="ZONE-A",
    model_id="persistence-v1",
    split_sha256="a" * 64,
    target_id=None,
):
    origin = BASE_TIME + timedelta(hours=index * 2)

    target = origin + timedelta(seconds=horizon_seconds)

    mature_at = target + timedelta(minutes=6)

    tolerance = 0.005

    scored = status == "RECONCILED"

    signed_error = actual - predicted if scored else None

    absolute_error = abs(signed_error) if scored else None

    outcome = None

    if scored:
        if absolute_error == 0:
            outcome = "EXACT_MATCH"

        elif absolute_error <= tolerance:
            outcome = "WITHIN_TOLERANCE"

        else:
            outcome = "OUTSIDE_TOLERANCE"

    record = {
        "reconciliation_version": "1.0.0",
        "assessment_context": "RETROSPECTIVE",
        "source_origin": "EXTERNAL",
        "alignment_policy": ("NEAREST_ELIGIBLE_UNAMBIGUOUS_V1"),
        "forecast_id": (f"forecast-{sensor_id}-{horizon_seconds}-{index}"),
        "split_sha256": split_sha256,
        "model_id": model_id,
        "forecast_method": "PERSISTENCE",
        "zone_id": zone_id,
        "sensor_instance_id": sensor_id,
        "family": "soil_moisture",
        "unit": "fraction",
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "horizon_seconds": horizon_seconds,
        "reconciled_as_of": AS_OF.isoformat(),
        "target_window_start": (target - timedelta(minutes=5)).isoformat(),
        "target_window_end": (target + timedelta(minutes=5)).isoformat(),
        "target_mature_at": mature_at.isoformat(),
        "target_tolerance_seconds": 300,
        "assumed_availability_delay_seconds": 60,
        "absolute_tolerance": tolerance,
        "predicted_value": predicted,
        "actual_value": (actual if scored else None),
        "actual_observation_id": (target_id or f"actual-{index}" if scored else None),
        "actual_observed_at": (target.isoformat() if scored else None),
        "actual_assumed_available_at": (
            (target + timedelta(minutes=1)).isoformat() if scored else None
        ),
        "alignment_error_seconds": (0.0 if scored else None),
        "signed_error": signed_error,
        "absolute_error": absolute_error,
        "outcome": outcome,
        "status": status,
        "production_approval": False,
    }

    return finalize_reconciliation(record)


def rehash(record):
    record.pop(
        "reconciliation_id",
        None,
    )

    record["reconciliation_id"] = "research-reconciliation:" + fingerprint(record)


def make_report(records):
    reference = records[0]

    return {
        "assessment_context": "RETROSPECTIVE",
        "production_approval": False,
        "zone_id": reference["zone_id"],
        "split_sha256": reference["split_sha256"],
        "reconciled_as_of": (reference["reconciled_as_of"]),
        "total_forecasts": len(records),
        "reconciliations": records,
    }


@pytest.fixture
def policy():
    return PerformancePolicy(
        policy_version="test-monitor-v1",
        minimum_examples=3,
        minimum_unique_targets=3,
        minimum_unique_origins=3,
        minimum_coverage=0.75,
        maximum_mae=0.02,
        maximum_outside_tolerance_rate=0.25,
    )


@pytest.fixture
def arguments(policy):
    records = [make_record(index) for index in range(4)]

    return {
        "reports": [make_report(records)],
        "as_of": AS_OF,
        "policies": {
            (
                "soil_moisture",
                "fraction",
            ): policy,
        },
    }


def test_successful_performance_report(
    arguments,
):
    report = build_performance_report(**arguments)

    assert report["within_research_policy_groups"] == 1

    assert report["unique_forecasts"] == 4


def test_mae_calculation(
    arguments,
):
    report = build_performance_report(**arguments)

    group = report["groups"][0]

    assert group["mae"] == pytest.approx(0.002)


def test_rmse_calculation(
    arguments,
):
    report = build_performance_report(**arguments)

    assert report["groups"][0]["rmse"] == pytest.approx(0.002)


def test_unique_actual_targets(
    arguments,
):
    report = build_performance_report(**arguments)

    assert report["groups"][0]["unique_actual_targets"] == 4


def test_unique_forecast_origins(
    arguments,
):
    report = build_performance_report(**arguments)

    assert report["groups"][0]["unique_forecast_origins"] == 4


def test_duplicate_reports_not_double_counted(
    arguments,
):
    arguments["reports"].append(deepcopy(arguments["reports"][0]))

    report = build_performance_report(**arguments)

    assert report["input_report_count"] == 2

    assert report["unique_forecasts"] == 4


def test_insufficient_evidence(
    arguments,
):
    arguments["reports"] = [make_report([make_record(0)])]

    report = build_performance_report(**arguments)

    group = report["groups"][0]

    assert group["status"] == ("INSUFFICIENT_EVIDENCE")

    assert group["recommended_action"] == ("COLLECT_MORE_EVIDENCE")


def test_repeated_actual_targets_not_independent(
    arguments,
):
    records = [
        make_record(
            index,
            target_id="shared-target",
        )
        for index in range(4)
    ]

    arguments["reports"] = [make_report(records)]

    report = build_performance_report(**arguments)

    group = report["groups"][0]

    assert group["unique_actual_targets"] == 1

    assert group["status"] == ("INSUFFICIENT_EVIDENCE")


def test_horizons_evaluated_separately(
    arguments,
):
    records = [
        make_record(
            0,
            horizon_seconds=horizon,
        )
        for horizon in (
            1800,
            3600,
            10800,
            86400,
        )
    ]

    arguments["reports"] = [make_report(records)]

    report = build_performance_report(**arguments)

    assert report["total_monitoring_groups"] == 4

    assert report["insufficient_evidence_groups"] == 4


def test_sensor_groups_separated(
    arguments,
):
    records = [
        make_record(
            index,
            sensor_id=sensor_id,
        )
        for sensor_id in (
            "SM-A1",
            "SM-A2",
        )
        for index in range(4)
    ]

    arguments["reports"] = [make_report(records)]

    report = build_performance_report(**arguments)

    assert report["total_monitoring_groups"] == 2


def test_high_forecast_error_requests_review(
    arguments,
):
    records = [
        make_record(
            index,
            actual=0.40,
        )
        for index in range(4)
    ]

    arguments["reports"] = [make_report(records)]

    report = build_performance_report(**arguments)

    group = report["groups"][0]

    assert group["status"] == ("REVIEW_REQUIRED")

    assert group["recommended_action"] == ("REVIEW_MODEL_AND_DATA")


def test_insufficient_coverage_requests_review(
    arguments,
):
    records = [make_record(index) for index in range(3)]

    records.extend(
        make_record(
            index,
            status="NO_ELIGIBLE_ACTUAL",
        )
        for index in (
            3,
            4,
        )
    )

    arguments["reports"] = [make_report(records)]

    report = build_performance_report(**arguments)

    group = report["groups"][0]

    assert group["coverage"] == (pytest.approx(0.6))

    assert group["recommended_action"] == ("INVESTIGATE_DATA_COVERAGE")


def test_outside_tolerance_policy(
    arguments,
):
    records = [
        make_record(
            index,
            actual=0.29,
        )
        for index in range(4)
    ]

    arguments["reports"] = [make_report(records)]

    report = build_performance_report(**arguments)

    group = report["groups"][0]

    assert group["outside_tolerance_rate"] == (1.0)

    assert "outside_tolerance_rate_exceeded" in group["performance_issues"]


def test_pending_to_reconciled_version(
    arguments,
):
    completed = make_record(0)

    pending = make_record(
        0,
        status="PENDING",
    )

    pending["reconciled_as_of"] = pending["forecast_origin"]

    rehash(pending)

    arguments["reports"] = [
        make_report([pending]),
        make_report([completed]),
    ]

    report = build_performance_report(**arguments)

    assert report["unique_forecasts"] == 1

    assert report["groups"][0]["reconciled_forecasts"] == 1


def test_future_reconciliation_excluded(
    arguments,
):
    arguments["as_of"] = AS_OF - timedelta(hours=1)

    report = build_performance_report(**arguments)

    assert report["unique_forecasts"] == 0

    assert report["groups"] == []


def test_conflicting_reconciliation_rejected(
    arguments,
):
    first = make_record(
        0,
        actual=0.282,
    )

    second = make_record(
        0,
        actual=0.285,
    )

    arguments["reports"] = [
        make_report([first]),
        make_report([second]),
    ]

    with pytest.raises(
        ValueError,
        match="Conflicting reconciliation",
    ):
        build_performance_report(**arguments)


def test_reconciliation_identity_tampering(
    arguments,
):
    record = arguments["reports"][0]["reconciliations"][0]

    record["actual_value"] = 0.99

    with pytest.raises(
        ValueError,
        match="Reconciliation identity mismatch",
    ):
        build_performance_report(**arguments)


def test_incorrect_error_calculation_rejected(
    arguments,
):
    record = arguments["reports"][0]["reconciliations"][0]

    record["absolute_error"] = 0.0

    rehash(record)

    with pytest.raises(
        ValueError,
        match="error calculation mismatch",
    ):
        build_performance_report(**arguments)


def test_missing_performance_policy(
    arguments,
):
    arguments["policies"] = {}

    with pytest.raises(
        ValueError,
        match="Missing monitoring policy",
    ):
        build_performance_report(**arguments)


def test_unresolved_forecasts_not_scored(
    arguments,
):
    arguments["reports"] = [
        make_report(
            [
                make_record(
                    0,
                    status="NO_ELIGIBLE_ACTUAL",
                )
            ]
        )
    ]

    report = build_performance_report(**arguments)

    group = report["groups"][0]

    assert group["mae"] is None

    assert group["reconciled_forecasts"] == 0


def test_no_automatic_retraining_authorization(
    arguments,
):
    report = build_performance_report(**arguments)

    assert report["automatic_retraining_authorized"] is False

    assert report["groups"][0]["automatic_retraining_authorized"] is False


def test_no_production_approval(
    arguments,
):
    report = build_performance_report(**arguments)

    assert report["production_approval"] is False


def test_deterministic_monitoring_report(
    arguments,
):
    first = build_performance_report(**arguments)

    second = build_performance_report(**arguments)

    assert first == second
