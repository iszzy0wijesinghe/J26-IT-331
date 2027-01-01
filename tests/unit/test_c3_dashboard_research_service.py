"""Tests for the read-only C3 research dashboard service."""

from __future__ import annotations

import gzip
import hashlib
import json

import pytest

from components.c3_forecasting.api.dashboard_research_service import (
    build_research_dashboard,
    find_latest_evaluated_run,
    read_research_json,
    resolve_artifact,
)
from components.c3_forecasting.api.dashboard_service import (
    DashboardIntegrityError,
)

RUN_ID = "hh_environmental_ml_20261219_025401_444753_06154f0c"


def write_report(
    path,
    document,
):
    """Write a small temporary test report and return its checksum."""

    path.parent.mkdir(
        parents=True,
        exist_ok=True,
    )

    raw = json.dumps(
        document,
        indent=2,
    ).encode("utf-8")

    path.write_bytes(raw)

    return hashlib.sha256(raw).hexdigest()


def research_metadata():

    return {
        "data_purpose": "RESEARCH",
        "production_approval": False,
    }


@pytest.fixture
def research_bundle(tmp_path):

    root = tmp_path / "research_runs"

    directory = root / RUN_ID

    independent = directory / "independent_test"

    independent.mkdir(
        parents=True,
    )

    dataset_sha256 = "a" * 64

    ml = {
        **research_metadata(),
        "ml_version": "environmental-ml-1.0.0",
        "feature_count": 10,
        "evaluated_group_count": 1,
        "candidate_attempt_count": 6,
        "fitted_candidate_count": 6,
        "eligible_candidate_count": 1,
        "validation_prediction_count": 20,
        "elapsed_seconds": 2.0,
    }

    ml_sha256 = write_report(
        directory / "environmental_ml_report.json",
        ml,
    )

    selection = {
        **research_metadata(),
        "selection_version": "environmental-champion-selection-1.0.0",
    }

    selection_sha256 = write_report(
        directory / "environmental_champion_selection.json",
        selection,
    )

    prediction = {
        "sensor_instance_id": "TEST-SENSOR-01",
        "predicted_value": 0.4,
        "actual_value": 0.41,
    }

    prediction_path = independent / "independent_test_predictions.jsonl.gz"

    prediction_data = gzip.compress((json.dumps(prediction) + "\n").encode("utf-8"))

    prediction_path.write_bytes(prediction_data)

    prediction_sha256 = hashlib.sha256(prediction_data).hexdigest()

    test = {
        **research_metadata(),
        "test_version": "environmental-independent-test-1.0.0",
        "status": "COMPLETED",
        "test_evaluated": True,
        "parent_dataset_sha256": dataset_sha256,
        "selection_report_sha256": selection_sha256,
        "ml_report_sha256": ml_sha256,
        "test_prediction_file": "independent_test_predictions.jsonl.gz",
        "test_prediction_sha256": prediction_sha256,
        "target_group_count": 1,
        "total_test_targets": 10,
        "scored_test_predictions": 9,
        "unscored_test_targets": 1,
        "overall_test_coverage": 0.9,
        "selected_strategy_test_coverage": 0.9,
        "groups_meeting_research_test_screen": 1,
        "review_required_groups": 0,
        "abstained_groups": 0,
        "groups": [
            {
                "zone_id": "TEST-ZONE",
                "sensor_instance_id": "TEST-SENSOR-01",
                "family": "soil_moisture",
                "horizon_seconds": 3600,
                "selected_model": "ridge",
                "test_status": "MEETS_RESEARCH_TEST_SCREEN",
                "test_metrics": {
                    "scored_examples": 9,
                    "coverage": 0.9,
                    "mae": 0.01,
                    "rmse": 0.02,
                    "bias": -0.005,
                },
                "matched_comparison": {
                    "matched_improvement_percent": 10.0,
                },
            },
        ],
    }

    test_path = independent / "environmental_independent_test_report.json"

    test_sha256 = write_report(
        test_path,
        test,
    )

    capability = {
        **research_metadata(),
        "capability_version": "environmental-horizon-capability-1.0.0",
        "source_test_report_sha256": test_sha256,
        "source_test_prediction_sha256": prediction_sha256,
        "parent_dataset_sha256": dataset_sha256,
        "selection_report_sha256": selection_sha256,
        "sensor_count": 1,
        "planned_horizons_seconds": [3600],
        "maximum_planned_horizon_seconds": 3600,
        "evaluated_group_count": 1,
        "passed_group_count": 1,
        "review_required_group_count": 0,
        "abstained_group_count": 0,
        "sensors": [
            {
                "zone_id": "TEST-ZONE",
                "sensor_instance_id": "TEST-SENSOR-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "planned_horizons_seconds": [3600],
                "passed_horizons_seconds": [3600],
                "review_required_horizons_seconds": [],
                "abstained_horizons_seconds": [],
                "unevaluated_horizons_seconds": [],
                "maximum_passed_horizon_seconds": 3600,
                "maximum_contiguous_grid_horizon_seconds": 3600,
                "has_gap_before_maximum": False,
            },
        ],
    }

    capability_path = independent / "environmental_horizon_capability.json"

    capability_sha256 = write_report(
        capability_path,
        capability,
    )

    thresholds = {
        **research_metadata(),
        "threshold_version": "adaptive-environmental-thresholds-1.0.0",
        "parent_dataset_sha256": dataset_sha256,
        "hazard_threshold_validated": False,
        "total_sensor_profiles": 1,
        "available_profiles": 1,
        "unavailable_profiles": 0,
        "total_reference_observations": 10,
        "sensors": [
            {
                "sensor_instance_id": "TEST-SENSOR-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "reference_observations": 10,
                "reference_minimum": 0.2,
                "reference_median": 0.3,
                "reference_maximum": 0.4,
                "thresholds": {
                    "lower_typical": 0.25,
                    "upper_typical": 0.35,
                },
            },
        ],
    }

    threshold_path = directory / "environmental_adaptive_thresholds.json"

    threshold_sha256 = write_report(
        threshold_path,
        thresholds,
    )

    uncertainty = {
        **research_metadata(),
        "calibration_version": "environmental-uncertainty-1.0.0",
        "source_capability_sha256": capability_sha256,
        "source_test_report_sha256": test_sha256,
        "requested_coverage": 0.9,
        "total_groups": 1,
        "total_calibration_examples": 0,
        "estimated_radius_groups": 0,
        "no_calibration_data_groups": 1,
        "blocked_groups": 0,
        "uncertainty_calibrated": False,
    }

    uncertainty_sha256 = write_report(
        directory / "environmental_uncertainty_readiness.json",
        uncertainty,
    )

    timeline = {
        **research_metadata(),
        "timeline_version": "environmental-forecast-timeline-1.0.0",
        "source_test_report_sha256": test_sha256,
        "source_capability_sha256": capability_sha256,
        "source_prediction_sha256": prediction_sha256,
        "selection_report_sha256": selection_sha256,
        "parent_dataset_sha256": dataset_sha256,
        "source_threshold_sha256": threshold_sha256,
        "source_uncertainty_sha256": uncertainty_sha256,
        "archived_predictions_used": True,
        "automatic_warning_authorized": False,
        "forecast_origin": "2021-12-10T06:30:00+00:00",
        "requested_horizons_seconds": [3600],
        "total_forecast_points": 1,
        "available_forecast_points": 1,
        "available_intervals": 0,
        "timeline": [
            {
                "sensors": [
                    {
                        "target_at": "2021-12-10T07:30:00+00:00",
                        "zone_id": "TEST-ZONE",
                        "sensor_instance_id": "TEST-SENSOR-01",
                        "horizon_seconds": 3600,
                        "predicted_value": 0.4,
                        "canonical_unit": "fraction",
                        "forecast_status": "ARCHIVED_RESEARCH_PREDICTION",
                        "reference_status": "STALE_REFERENCE",
                        "interval_status": "NO_CALIBRATION_DATA",
                    },
                ],
            },
        ],
    }

    timeline_path = directory / "environmental_timeline_20261219_145843.json"

    write_report(
        timeline_path,
        timeline,
    )

    return {
        "root": root,
        "directory": directory,
        "test_path": test_path,
        "capability_path": capability_path,
        "prediction_path": prediction_path,
        "threshold_path": threshold_path,
        "timeline_path": timeline_path,
    }


def build(bundle):

    return build_research_dashboard(research_root=bundle["root"])


def test_missing_research_directory(tmp_path):

    report = build_research_dashboard(research_root=tmp_path / "missing")

    assert report["status"] == "NO_EVALUATED_RESEARCH_RUN"


def test_empty_research_directory(tmp_path):

    report = build_research_dashboard(research_root=tmp_path)

    assert report["sensor_capabilities"] == []


def test_research_run_discovered(research_bundle):

    result = find_latest_evaluated_run(research_bundle["root"])

    assert result.name == RUN_ID


def test_incomplete_newer_run_excluded(research_bundle):

    newer = research_bundle["root"] / "hh_environmental_ml_20261220_010101_123456_aabbccdd"

    newer.mkdir()

    assert build(research_bundle)["run_id"] == RUN_ID


def test_successful_dashboard(research_bundle):

    result = build(research_bundle)

    assert result["status"] == "RESEARCH_EVIDENCE_AVAILABLE"
    assert result["artifact_consistency_verified"] is True


def test_research_source_preserved(research_bundle):

    result = build(research_bundle)

    assert result["source_origin"] == "EXTERNAL"
    assert result["data_purpose"] == "RESEARCH"


def test_training_summary(research_bundle):

    result = build(research_bundle)

    assert result["model_training"]["fitted_candidate_count"] == 6


def test_independent_test_coverage(research_bundle):

    result = build(research_bundle)

    assert result["summary"]["overall_test_coverage"] == 0.9


def test_sensor_capability(research_bundle):

    result = build(research_bundle)

    sensor = result["sensor_capabilities"][0]

    assert sensor["passed_horizons_seconds"] == [3600]


def test_model_performance(research_bundle):

    result = build(research_bundle)

    group = result["model_performance"][0]

    assert group["mae"] == 0.01
    assert group["rmse"] == 0.02
    assert group["bias"] == -0.005


def test_model_unit_preserved(research_bundle):

    result = build(research_bundle)

    assert result["model_performance"][0]["canonical_unit"] == "fraction"


def test_archived_prediction_preserved(research_bundle):

    result = build(research_bundle)

    assert result["archived_points"][0]["predicted_value"] == 0.4


def test_zero_prediction_preserved(research_bundle):

    path = research_bundle["timeline_path"]

    report = json.loads(path.read_text())

    report["timeline"][0]["sensors"][0]["predicted_value"] = 0.0

    write_report(path, report)

    result = build(research_bundle)

    assert result["archived_points"][0]["predicted_value"] == 0.0


def test_blocked_prediction_suppressed(research_bundle):

    path = research_bundle["timeline_path"]

    report = json.loads(path.read_text())

    point = report["timeline"][0]["sensors"][0]

    point["forecast_status"] = "BLOCKED_BY_RESEARCH_SCREEN"

    write_report(path, report)

    result = build(research_bundle)

    assert result["archived_points"][0]["predicted_value"] is None


def test_thresholds_available(research_bundle):

    result = build(research_bundle)

    assert result["thresholds"]["available_profiles"] == 1

    assert result["thresholds"]["hazard_threshold_validated"] is False


def test_unavailable_uncertainty_preserved(research_bundle):

    result = build(research_bundle)

    assert result["uncertainty"]["total_calibration_examples"] == 0

    assert result["uncertainty"]["uncertainty_calibrated"] is False


def test_missing_optional_timeline(research_bundle):

    research_bundle["timeline_path"].unlink()

    result = build(research_bundle)

    assert result["archived_timeline"] is None
    assert result["archived_points"] == []
    assert result["status"] == "RESEARCH_EVIDENCE_AVAILABLE"


def test_modified_test_report_rejected(research_bundle):

    path = research_bundle["test_path"]

    path.write_bytes(path.read_bytes() + b"\n")

    with pytest.raises(DashboardIntegrityError):
        build(research_bundle)


def test_modified_prediction_file_rejected(research_bundle):

    path = research_bundle["prediction_path"]

    path.write_bytes(b"modified")

    with pytest.raises(DashboardIntegrityError):
        build(research_bundle)


def test_modified_threshold_report_rejected(research_bundle):

    path = research_bundle["threshold_path"]

    path.write_bytes(path.read_bytes() + b"\n")

    with pytest.raises(DashboardIntegrityError):
        build(research_bundle)


def test_missing_prediction_file_rejected(research_bundle):

    research_bundle["prediction_path"].unlink()

    with pytest.raises(DashboardIntegrityError):
        build(research_bundle)


def test_non_research_report_rejected(tmp_path):

    write_report(
        tmp_path / "report.json",
        {
            "data_purpose": "OPERATIONAL",
            "production_approval": False,
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_research_json(
            tmp_path,
            "report.json",
        )


def test_unexpected_production_approval_rejected(tmp_path):

    write_report(
        tmp_path / "report.json",
        {
            "data_purpose": "RESEARCH",
            "production_approval": True,
        },
    )

    with pytest.raises(DashboardIntegrityError):
        read_research_json(
            tmp_path,
            "report.json",
        )


def test_path_traversal_rejected(tmp_path):

    with pytest.raises(DashboardIntegrityError):
        resolve_artifact(
            tmp_path,
            "../outside.json",
        )


def test_absolute_path_rejected(tmp_path):

    with pytest.raises(DashboardIntegrityError):
        resolve_artifact(
            tmp_path,
            str(tmp_path / "report.json"),
        )


def test_nonfinite_json_rejected(tmp_path):

    path = tmp_path / "report.json"

    write_report(
        path,
        {
            **research_metadata(),
            "value": float("nan"),
        },
    )

    with pytest.raises(ValueError):
        read_research_json(
            tmp_path,
            "report.json",
        )


def test_no_new_forecasts_generated(research_bundle):

    result = build(research_bundle)

    assert result["new_forecasts_generated"] is False


def test_no_automatic_retraining(research_bundle):

    result = build(research_bundle)

    assert result["models_retrained"] is False


def test_no_operational_forecast_claim(research_bundle):

    result = build(research_bundle)

    assert result["live_operational_forecasts"] is False


def test_no_automatic_warnings(research_bundle):

    result = build(research_bundle)

    assert result["automatic_warning_authorized"] is False


def test_no_production_approval(research_bundle):

    result = build(research_bundle)

    assert result["production_approval"] is False


def test_deterministic_dashboard(research_bundle):

    first = build(research_bundle)

    second = build(research_bundle)

    assert first == second
