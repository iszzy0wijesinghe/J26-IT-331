"""Tests for the C3 dynamic research horizon capability engine."""

import hashlib
import json
from datetime import UTC, datetime, timedelta, timezone

import pytest

from components.c3_forecasting.environmental_horizon_capability import (
    ABSTAINED,
    NOT_EVALUATED,
    PASSED,
    REVIEW_REQUIRED,
    assess_requested_date,
    assess_requested_horizon,
    build_horizon_capability,
    contiguous_prefix,
    load_verified_test_report,
    normalize_horizons,
)

HORIZONS = [1800, 3600, 10800, 21600, 43200, 86400]

SOURCE_HASH = "a" * 64


def make_group(
    horizon: int,
    *,
    sensor: str = "SM-01",
    zone: str = "ZONE-A",
    family: str = "soil_moisture",
    unit: str = "fraction",
    status: str = PASSED,
):
    """Create a test evaluation group."""

    scored = 0 if status == ABSTAINED else 100

    return {
        "zone_id": zone,
        "sensor_instance_id": sensor,
        "family": family,
        "canonical_unit": unit,
        "horizon_seconds": horizon,
        "test_status": status,
        "selected_strategy": ("ABSTAIN" if status == ABSTAINED else "BASELINE"),
        "selected_model": (None if status == ABSTAINED else "persistence"),
        "test_metrics": {
            "total_examples": 100,
            "scored_examples": scored,
            "coverage": scored / 100,
            "mae": 0.01 if scored else None,
            "rmse": 0.02 if scored else None,
            "bias": -0.001 if scored else None,
            "p90_absolute_error": (0.025 if scored else None),
        },
        "matched_comparison": {
            "matched_improvement_percent": (0.0 if scored else None),
        },
        "review_reasons": (["MODEL_REVIEW_REQUIRED"] if status == REVIEW_REQUIRED else []),
        "production_approval": False,
    }


def make_report(groups):
    """Create a complete independent evaluation report."""

    return {
        "test_version": "environmental-independent-test-1.0.0",
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "assessment_context": "RETROSPECTIVE",
        "test_evaluated": True,
        "models_retrained": False,
        "replacement_models_selected": False,
        "production_approval": False,
        "target_group_count": len(groups),
        "parent_dataset_sha256": "b" * 64,
        "selection_report_sha256": "c" * 64,
        "test_prediction_sha256": "d" * 64,
        "test_prediction_file": "predictions.jsonl.gz",
        "total_test_targets": sum(group["test_metrics"]["total_examples"] for group in groups),
        "scored_test_predictions": sum(
            group["test_metrics"]["scored_examples"] for group in groups
        ),
        "groups_meeting_research_test_screen": sum(
            group["test_status"] == PASSED for group in groups
        ),
        "review_required_groups": sum(group["test_status"] == REVIEW_REQUIRED for group in groups),
        "abstained_groups": sum(group["test_status"] == ABSTAINED for group in groups),
        "groups": groups,
    }


def build(groups, horizons=None):
    """Build a capability report from test groups."""

    return build_horizon_capability(
        make_report(groups),
        planned_horizons=(HORIZONS if horizons is None else horizons),
        source_report_sha256=SOURCE_HASH,
    )


def request(capability, horizon, **kwargs):
    """Assess a requested test horizon."""

    return assess_requested_horizon(
        capability,
        zone_id=kwargs.get("zone", "ZONE-A"),
        sensor_instance_id=kwargs.get("sensor", "SM-01"),
        horizon_seconds=horizon,
    )


def test_full_horizon_capability():
    result = build([make_group(horizon) for horizon in HORIZONS])

    sensor = result["sensors"][0]

    assert sensor["passed_horizons_seconds"] == HORIZONS

    assert sensor["maximum_passed_horizon_seconds"] == 86400

    assert sensor["maximum_contiguous_grid_horizon_seconds"] == 86400


def test_dynamic_longer_horizon():
    horizons = [
        3600,
        86400,
        604800,
        2592000,
    ]

    result = build(
        [make_group(horizon) for horizon in horizons],
        horizons=horizons,
    )

    assert result["sensors"][0]["maximum_passed_horizon_seconds"] == 2592000


def test_horizons_sorted():
    assert normalize_horizons([86400, 1800, 3600]) == [1800, 3600, 86400]


def test_duplicate_horizons_rejected():
    with pytest.raises(ValueError, match="Duplicate planned"):
        normalize_horizons([1800, 1800])


@pytest.mark.parametrize("value", [0, -1, True, 1.5])
def test_invalid_horizon_rejected(value):
    with pytest.raises(ValueError, match="positive integer"):
        normalize_horizons([value])


def test_empty_horizons_rejected():
    with pytest.raises(ValueError, match="At least one"):
        normalize_horizons([])


def test_review_breaks_contiguous_grid():
    groups = [
        make_group(1800),
        make_group(3600, status=REVIEW_REQUIRED),
        make_group(10800),
        make_group(21600),
    ]

    result = build(groups)

    sensor = result["sensors"][0]

    assert sensor["maximum_passed_horizon_seconds"] == 21600

    assert sensor["maximum_contiguous_grid_horizon_seconds"] == 1800

    assert sensor["review_required_horizons_seconds"] == [3600]

    assert sensor["has_gap_before_maximum"] is True


def test_first_horizon_failed():
    result = build(
        [
            make_group(1800, status=REVIEW_REQUIRED),
            make_group(3600),
            make_group(10800),
        ]
    )

    sensor = result["sensors"][0]

    assert sensor["maximum_passed_horizon_seconds"] == 10800

    assert sensor["maximum_contiguous_grid_horizon_seconds"] is None

    assert sensor["contiguous_grid_prefix_seconds"] == []


def test_missing_horizon_preserved():
    result = build(
        [
            make_group(1800),
            make_group(10800),
        ]
    )

    sensor = result["sensors"][0]

    assert 3600 in sensor["unevaluated_horizons_seconds"]

    assert sensor["horizons"][1]["test_status"] == NOT_EVALUATED

    assert sensor["horizons"][1]["coverage"] is None


def test_abstention_preserved():
    result = build(
        [
            make_group(1800),
            make_group(3600, status=ABSTAINED),
        ]
    )

    sensor = result["sensors"][0]

    assert sensor["abstained_horizons_seconds"] == [3600]

    assert sensor["horizons"][1]["selected_model"] is None


def test_no_passed_horizons():
    result = build(
        [
            make_group(1800, status=ABSTAINED),
            make_group(3600, status=REVIEW_REQUIRED),
        ]
    )

    sensor = result["sensors"][0]

    assert sensor["passed_horizons_seconds"] == []

    assert sensor["maximum_passed_horizon_seconds"] is None


def test_common_horizon_capability():
    result = build(
        [
            make_group(1800, sensor="SM-01"),
            make_group(3600, sensor="SM-01"),
            make_group(10800, sensor="SM-01"),
            make_group(
                1800,
                sensor="SM-02",
                status=REVIEW_REQUIRED,
            ),
            make_group(3600, sensor="SM-02"),
        ]
    )

    assert result["sensor_count"] == 2

    assert result["all_reported_sensors_common_passed_horizons_seconds"] == [3600]

    assert result["maximum_common_grid_horizon_seconds"] is None


def test_multiple_zones_separated():
    result = build(
        [
            make_group(1800, zone="ZONE-A"),
            make_group(1800, zone="ZONE-B"),
        ]
    )

    assert result["sensor_count"] == 2


def test_duplicate_group_rejected():
    with pytest.raises(ValueError, match="Duplicate sensor"):
        build(
            [
                make_group(1800),
                make_group(1800),
            ]
        )


def test_conflicting_sensor_identity_rejected():
    with pytest.raises(ValueError, match="Conflicting sensor"):
        build(
            [
                make_group(1800),
                make_group(
                    3600,
                    unit="percent",
                ),
            ]
        )


def test_outside_planned_grid_rejected():
    with pytest.raises(ValueError, match="outside planned grid"):
        build([make_group(900)])


def test_requested_exact_horizon():
    result = build([make_group(1800)])

    decision = request(result, 1800)

    assert decision["status"] == PASSED

    assert decision["passed_research_screen"] is True

    assert decision["forecast_generated"] is False


def test_no_interpolation():
    result = build(
        [
            make_group(1800),
            make_group(3600),
        ]
    )

    decision = request(result, 2700)

    assert decision["status"] == "UNTESTED_HORIZON"

    assert decision["passed_research_screen"] is False


def test_no_extrapolation():
    result = build([make_group(horizon) for horizon in HORIZONS])

    decision = request(result, 86400 * 365)

    assert decision["status"] == "UNTESTED_HORIZON"

    assert decision["passed_research_screen"] is False


def test_unknown_sensor():
    result = build([make_group(1800)])

    decision = request(
        result,
        1800,
        sensor="UNKNOWN-SENSOR",
    )

    assert decision["status"] == "UNKNOWN_SENSOR"


def test_requested_review_horizon():
    result = build([make_group(1800, status=REVIEW_REQUIRED)])

    decision = request(result, 1800)

    assert decision["status"] == REVIEW_REQUIRED

    assert decision["passed_research_screen"] is False


def test_requested_missing_horizon():
    result = build([make_group(1800)])

    decision = request(result, 3600)

    assert decision["status"] == NOT_EVALUATED


def test_requested_abstained_horizon():
    result = build([make_group(1800, status=ABSTAINED)])

    decision = request(result, 1800)

    assert decision["status"] == ABSTAINED


def test_requested_date_exact_horizon():
    result = build([make_group(3600)])

    origin = datetime(2022, 1, 1, tzinfo=UTC)

    target = origin + timedelta(hours=1)

    decision = assess_requested_date(
        result,
        zone_id="ZONE-A",
        sensor_instance_id="SM-01",
        forecast_origin=origin,
        target_at=target,
    )

    assert decision["requested_horizon_seconds"] == 3600

    assert decision["status"] == PASSED


def test_requested_date_timezone_conversion():
    result = build([make_group(3600)])

    colombo = timezone(timedelta(hours=5, minutes=30))

    origin = datetime(
        2022,
        1,
        1,
        5,
        30,
        tzinfo=colombo,
    )

    target = datetime(
        2022,
        1,
        1,
        1,
        0,
        tzinfo=UTC,
    )

    decision = assess_requested_date(
        result,
        zone_id="ZONE-A",
        sensor_instance_id="SM-01",
        forecast_origin=origin,
        target_at=target,
    )

    assert decision["requested_horizon_seconds"] == 3600


def test_past_target_rejected():
    result = build([make_group(1800)])

    origin = datetime(2022, 1, 1, tzinfo=UTC)

    with pytest.raises(ValueError, match="Target must be after"):
        assess_requested_date(
            result,
            zone_id="ZONE-A",
            sensor_instance_id="SM-01",
            forecast_origin=origin,
            target_at=origin - timedelta(hours=1),
        )


def test_naive_datetime_rejected():
    result = build([make_group(1800)])

    origin = datetime(2022, 1, 1)

    with pytest.raises(ValueError, match="Timezone-aware"):
        assess_requested_date(
            result,
            zone_id="ZONE-A",
            sensor_instance_id="SM-01",
            forecast_origin=origin,
            target_at=origin + timedelta(hours=1),
        )


def test_subsecond_horizon_rejected():
    result = build([make_group(1800)])

    origin = datetime(2022, 1, 1, tzinfo=UTC)

    with pytest.raises(ValueError, match="Subsecond"):
        assess_requested_date(
            result,
            zone_id="ZONE-A",
            sensor_instance_id="SM-01",
            forecast_origin=origin,
            target_at=origin + timedelta(seconds=1800.5),
        )


def test_historical_error_preserved():
    result = build([make_group(1800)])

    entry = result["sensors"][0]["horizons"][0]

    assert entry["historical_p90_absolute_error"] == 0.025

    assert entry["uncertainty_calibrated"] is False

    assert result["historical_errors_are_descriptive_only"]


def test_invalid_coverage_rejected():
    group = make_group(1800)

    group["test_metrics"]["coverage"] = 0.5

    with pytest.raises(ValueError, match="Incorrect test coverage"):
        build([group])


def test_invalid_mae_rejected():
    group = make_group(1800)

    group["test_metrics"]["mae"] = float("nan")

    with pytest.raises(ValueError, match="must be finite"):
        build([group])


def test_incomplete_report_rejected():
    report = make_report([make_group(1800)])

    report["status"] = "INCOMPLETE"

    with pytest.raises(ValueError, match="incomplete"):
        build_horizon_capability(
            report,
            planned_horizons=HORIZONS,
            source_report_sha256=SOURCE_HASH,
        )


def test_invalid_status_count_rejected():
    report = make_report([make_group(1800)])

    report["groups_meeting_research_test_screen"] = 10

    with pytest.raises(ValueError, match="status count mismatch"):
        build_horizon_capability(
            report,
            planned_horizons=HORIZONS,
            source_report_sha256=SOURCE_HASH,
        )


def test_no_automatic_operational_approval():
    result = build([make_group(horizon) for horizon in HORIZONS])

    assert result["production_approval"] is False

    assert result["landslide_prediction_validated"] is False

    assert result["forecast_reliability_established"] is False

    assert result["extrapolation_authorized"] is False

    assert result["interpolation_authorized"] is False

    decision = request(result, 1800)

    assert decision["operational_forecast_authorized"] is False


def test_no_model_replacement():
    result = build([make_group(1800, status=REVIEW_REQUIRED)])

    assert result["replacement_models_selected"] is False

    entry = result["sensors"][0]["horizons"][0]

    assert entry["selected_model"] == "persistence"


def test_contiguous_prefix():
    assert contiguous_prefix(
        [1800, 3600, 10800],
        [1800, 10800],
    ) == [1800]


def write_verified_report(tmp_path):
    """Write temporary evidence for checksum tests."""

    prediction_path = tmp_path / "predictions.jsonl.gz"

    prediction_path.write_bytes(b"test-prediction-evidence")

    report = make_report([make_group(1800)])

    report["test_prediction_sha256"] = hashlib.sha256(prediction_path.read_bytes()).hexdigest()

    path = tmp_path / "test_report.json"

    path.write_text(
        json.dumps(report),
        encoding="utf-8",
    )

    checksum = hashlib.sha256(path.read_bytes()).hexdigest()

    return path, prediction_path, checksum


def test_verified_report_loaded(tmp_path):
    path, _, checksum = write_verified_report(tmp_path)

    report = load_verified_test_report(path, checksum)

    assert report["status"] == "COMPLETED"


def test_modified_report_rejected(tmp_path):
    path, _, checksum = write_verified_report(tmp_path)

    path.write_bytes(path.read_bytes() + b" ")

    with pytest.raises(ValueError, match="report checksum"):
        load_verified_test_report(path, checksum)


def test_modified_prediction_evidence_rejected(tmp_path):
    path, prediction, checksum = write_verified_report(tmp_path)

    prediction.write_bytes(b"modified evidence")

    with pytest.raises(ValueError, match="prediction checksum"):
        load_verified_test_report(path, checksum)


def test_invalid_prediction_path_rejected(tmp_path):
    path, _, _ = write_verified_report(tmp_path)

    report = json.loads(path.read_text(encoding="utf-8"))

    report["test_prediction_file"] = "../predictions.gz"

    path.write_text(
        json.dumps(report),
        encoding="utf-8",
    )

    checksum = hashlib.sha256(path.read_bytes()).hexdigest()

    with pytest.raises(ValueError, match="Invalid test prediction"):
        load_verified_test_report(path, checksum)
