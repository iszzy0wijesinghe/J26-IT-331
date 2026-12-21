"""Tests for GeoNex C3 operational champion selection."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting import (
    operational_champion_selection as selection,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

ORIGIN = datetime(
    2026,
    12,
    21,
    10,
    0,
    tzinfo=UTC,
)


def make_prediction(
    model_id="model_a",
    model_name="ridge",
    horizon_seconds=3600,
    sensor_id="SM-01",
    zone_id="ZONE-01",
    predicted_value=0.45,
):
    """Construct an identified development forecast."""

    identity = {
        "snapshot_sha256": "a" * 64,
        "model_id": model_id,
        "model_artifact_sha256": "b" * 64,
        "source_origin": "PHYSICAL_DEMO",
        "zone_id": zone_id,
        "sensor_instance_id": sensor_id,
        "forecast_origin": ORIGIN.isoformat(),
        "horizon_seconds": horizon_seconds,
        "target_at": (ORIGIN + timedelta(seconds=horizon_seconds)).isoformat(),
    }

    return {
        **identity,
        "prediction_id": canonical_sha256(identity),
        "model_name": model_name,
        "model_contract_sha256": "c" * 64,
        "registration_receipt_sha256": "d" * 64,
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "calibration_version": "1.0.0",
        "predicted_value": predicted_value,
        "persistence_value": 0.40,
        "prediction_status": ("DEVELOPMENT_SENSOR_FORECAST"),
        "uncertainty_status": "NOT_CALIBRATED",
        "actual_reconciled": False,
        "actual_value": None,
        "production_approval": False,
    }


def make_inference(predictions):
    """Construct an integrity-protected inference fixture."""

    first = predictions[0] if predictions else None

    source_origin = first["source_origin"] if first is not None else "PHYSICAL_DEMO"

    forecast_origin = first["forecast_origin"] if first is not None else ORIGIN.isoformat()

    snapshot_sha256 = first["snapshot_sha256"] if first is not None else "a" * 64

    report = {
        "inference_version": ("operational-ml-inference-1.0.0"),
        "status": (
            "DEVELOPMENT_PREDICTIONS_AVAILABLE" if predictions else "NO_REGISTERED_MODEL_CANDIDATES"
        ),
        "source_origin": source_origin,
        "forecast_origin": forecast_origin,
        "snapshot_sha256": snapshot_sha256,
        "requested_horizon_seconds": None,
        "prediction_count": len(predictions),
        "generated_horizons_seconds": sorted(
            {prediction["horizon_seconds"] for prediction in predictions}
        ),
        "predictions": predictions,
        "predictions_generated": bool(predictions),
        "development_forecasts_only": True,
        "champion_selection_completed": False,
        "landslide_predictions_generated": False,
        "forecasting_authorized": False,
        "automatic_warning_authorized": False,
        "production_approval": False,
    }

    report["inference_report_sha256"] = canonical_sha256(report)

    return report


def make_metadata(
    prediction,
    *,
    mae=0.01,
    rmse=0.02,
    dataset_sha256=None,
):
    """Construct comparable candidate validation metadata."""

    row_ids = [f"validation-{index}" for index in range(40)]

    training_ids = [f"training-{index}" for index in range(120)]

    return {
        "source_origin": prediction["source_origin"],
        "zone_id": prediction["zone_id"],
        "target_sensor_instance_id": (prediction["sensor_instance_id"]),
        "target_family": prediction["family"],
        "target_canonical_unit": (prediction["canonical_unit"]),
        "target_calibration_version": (prediction["calibration_version"]),
        "horizon_seconds": prediction["horizon_seconds"],
        "training_dataset_sha256": (dataset_sha256 or "e" * 64),
        "training_split_sha256": "f" * 64,
        "registry_sha256": "1" * 64,
        "readiness_policy_sha256": "2" * 64,
        "feature_config_sha256": "3" * 64,
        "cross_sensor_config_sha256": "4" * 64,
        "training_row_ids": training_ids,
        "validation_row_ids": row_ids,
        "training_example_count": 120,
        "validation_example_count": 40,
        "ml_configuration": {
            "random_state": 42,
            "minimum_validation_coverage": 0.90,
        },
        "runtime_versions": {
            "python": "3.12.10",
        },
        "validation_results": {
            "validation_examples": 40,
            "planned_validation_examples": 40,
            "validation_coverage": 1.0,
            "common_target_count": 40,
            "common_target_coverage": 1.0,
            "candidate_metrics": {
                "sample_count": 40,
                "mae": mae,
                "rmse": rmse,
            },
            "improvement_percent": 20.0,
            "eligible_for_selection": True,
            "rejection_reasons": [],
        },
    }


def execute_selection(
    monkeypatch,
    tmp_path,
    predictions,
    metadata_by_model=None,
):
    """Run the selection rules with controlled verified metadata."""

    if metadata_by_model is None:
        metadata_by_model = {
            prediction["model_id"]: make_metadata(prediction) for prediction in predictions
        }

    def load_metadata(
        *,
        prediction,
        registry_directory,
    ):
        value = metadata_by_model[prediction["model_id"]]

        if isinstance(value, Exception):
            raise value

        return deepcopy(value)

    monkeypatch.setattr(
        selection,
        "load_verified_selection_metadata",
        load_metadata,
    )

    return selection.build_operational_champion_selection(
        inference_report=make_inference(predictions),
        registry_directory=tmp_path,
    )


def test_empty_inference(
    monkeypatch,
    tmp_path,
):
    report = execute_selection(
        monkeypatch,
        tmp_path,
        [],
    )

    assert report["status"] == "NO_FORECAST_CANDIDATES"

    assert report["selected_champion_count"] == 0

    assert report["champion_selection_completed"] is False


def test_single_eligible_model(
    monkeypatch,
    tmp_path,
):
    prediction = make_prediction()

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [prediction],
    )

    assert report["selected_champion_count"] == 1

    assert report["decisions"][0]["selected_model_id"] == "model_a"

    assert report["champion_selection_completed"] is True


def test_lower_mae_selected(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_a", "ridge")

    second = make_prediction(
        "model_b",
        "random_forest",
    )

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": make_metadata(
                first,
                mae=0.02,
            ),
            "model_b": make_metadata(
                second,
                mae=0.01,
            ),
        },
    )

    assert report["decisions"][0]["selected_model_id"] == "model_b"


def test_rmse_tie_break(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_a", "ridge")

    second = make_prediction(
        "model_b",
        "random_forest",
    )

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": make_metadata(
                first,
                mae=0.01,
                rmse=0.03,
            ),
            "model_b": make_metadata(
                second,
                mae=0.01,
                rmse=0.02,
            ),
        },
    )

    assert report["decisions"][0]["selected_model_id"] == "model_b"


def test_deterministic_tie_break(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_z")

    second = make_prediction("model_a")

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
    )

    assert report["decisions"][0]["selected_model_id"] == "model_a"


def test_different_datasets_not_ranked(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_a")

    second = make_prediction("model_b")

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": make_metadata(first),
            "model_b": make_metadata(
                second,
                dataset_sha256="9" * 64,
            ),
        },
    )

    assert report["selected_champion_count"] == 0

    assert report["decisions"][0]["status"] == selection.INCOMPARABLE


def test_different_validation_rows_not_ranked(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_a")

    second = make_prediction("model_b")

    second_metadata = make_metadata(second)

    second_metadata["validation_row_ids"][0] = "different-validation-row"

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": make_metadata(first),
            "model_b": second_metadata,
        },
    )

    assert report["selected_champion_count"] == 0

    assert report["decisions"][0]["status"] == selection.INCOMPARABLE


def test_incomplete_scored_rows_not_ranked(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_a")

    second = make_prediction("model_b")

    first_metadata = make_metadata(first)

    validation = first_metadata["validation_results"]

    validation["validation_examples"] = 39

    validation["common_target_count"] = 39

    validation["candidate_metrics"]["sample_count"] = 39

    validation["validation_coverage"] = 39 / 40

    validation["common_target_coverage"] = 39 / 40

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": first_metadata,
            "model_b": make_metadata(second),
        },
    )

    assert report["selected_champion_count"] == 0

    assert report["decisions"][0]["status"] == selection.INCOMPARABLE


def test_failed_verification_rejected(
    monkeypatch,
    tmp_path,
):
    prediction = make_prediction()

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [prediction],
        {
            "model_a": ValueError("Independent verification failed"),
        },
    )

    assert report["rejected_candidate_count"] == 1

    assert report["selected_champion_count"] == 0


def test_valid_model_survives_rejection(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_a")

    second = make_prediction("model_b")

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": ValueError("Artifact modified"),
            "model_b": make_metadata(second),
        },
    )

    assert report["selected_champion_count"] == 1

    assert report["rejected_candidate_count"] == 1

    assert report["decisions"][0]["selected_model_id"] == "model_b"


def test_validation_policy_failure(
    monkeypatch,
    tmp_path,
):
    prediction = make_prediction()

    metadata = make_metadata(prediction)

    metadata["validation_results"]["eligible_for_selection"] = False

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [prediction],
        {"model_a": metadata},
    )

    assert report["selected_champion_count"] == 0

    assert report["rejected_candidate_count"] == 1


@pytest.mark.parametrize(
    "invalid",
    [
        -1.0,
        float("nan"),
        float("inf"),
        True,
    ],
)
def test_invalid_mae_rejected(
    monkeypatch,
    tmp_path,
    invalid,
):
    prediction = make_prediction()

    metadata = make_metadata(
        prediction,
        mae=invalid,
    )

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [prediction],
        {"model_a": metadata},
    )

    assert report["rejected_candidate_count"] == 1

    assert report["selected_champion_count"] == 0


def test_multiple_sensor_champions(
    monkeypatch,
    tmp_path,
):
    first = make_prediction(
        "model_a",
        sensor_id="SM-01",
    )

    second = make_prediction(
        "model_b",
        sensor_id="SM-02",
    )

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
    )

    assert report["selection_group_count"] == 2

    assert report["selected_champion_count"] == 2


def test_multiple_zone_champions(
    monkeypatch,
    tmp_path,
):
    first = make_prediction(
        "model_a",
        zone_id="ZONE-01",
    )

    second = make_prediction(
        "model_b",
        zone_id="ZONE-02",
    )

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
    )

    assert report["selected_champion_count"] == 2

    assert report["champion_timeline"]["zone_count"] == 2


def test_dynamic_horizon_champions(
    monkeypatch,
    tmp_path,
):
    horizons = [
        1800,
        3600,
        21600,
        86400,
        604800,
        31536000,
    ]

    predictions = [
        make_prediction(
            model_id=f"model_{index}",
            horizon_seconds=horizon,
        )
        for index, horizon in enumerate(horizons)
    ]

    report = execute_selection(
        monkeypatch,
        tmp_path,
        predictions,
    )

    assert report["selected_horizons_seconds"] == horizons

    assert report["champion_timeline"]["maximum_available_horizon_seconds"] == 31536000


def test_partial_champion_selection(
    monkeypatch,
    tmp_path,
):
    first = make_prediction(
        "model_a",
        horizon_seconds=3600,
    )

    second = make_prediction(
        "model_b",
        horizon_seconds=86400,
    )

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": make_metadata(first),
            "model_b": ValueError("Missing evidence"),
        },
    )

    assert report["status"] == "PARTIAL_CHAMPION_SELECTION"

    assert report["selected_champion_count"] == 1

    assert report["unresolved_selection_group_count"] == 1


def test_champion_timeline_value(
    monkeypatch,
    tmp_path,
):
    first = make_prediction(
        "model_a",
        predicted_value=0.45,
    )

    second = make_prediction(
        "model_b",
        predicted_value=0.60,
    )

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
        {
            "model_a": make_metadata(
                first,
                mae=0.02,
            ),
            "model_b": make_metadata(
                second,
                mae=0.01,
            ),
        },
    )

    timeline = report["champion_timeline"]

    point = timeline["sensors"][0]["timeline_points"][0]

    assert point["predicted_value"] == 0.60

    assert point["selected_model_id"] == "model_b"


def test_original_candidate_ids_preserved(
    monkeypatch,
    tmp_path,
):
    first = make_prediction("model_a")

    second = make_prediction("model_b")

    report = execute_selection(
        monkeypatch,
        tmp_path,
        [first, second],
    )

    decision = report["decisions"][0]

    assert set(decision["original_prediction_ids"]) == {
        first["prediction_id"],
        second["prediction_id"],
    }


def test_parent_inference_unchanged(
    tmp_path,
):
    parent = make_inference([])

    original = deepcopy(parent)

    selection.build_operational_champion_selection(
        inference_report=parent,
        registry_directory=tmp_path,
    )

    assert parent == original


def test_parent_checksum_tampering(
    tmp_path,
):
    parent = make_inference([])

    parent["forecast_origin"] = "2027-01-01T00:00:00+00:00"

    with pytest.raises(
        ValueError,
        match="checksum",
    ):
        selection.build_operational_champion_selection(
            inference_report=parent,
            registry_directory=tmp_path,
        )


def test_selection_report_integrity(
    monkeypatch,
    tmp_path,
):
    report = execute_selection(
        monkeypatch,
        tmp_path,
        [make_prediction()],
    )

    payload = deepcopy(report)

    checksum = payload.pop("champion_selection_sha256")

    assert canonical_sha256(payload) == checksum


def test_champion_timeline_integrity(
    monkeypatch,
    tmp_path,
):
    report = execute_selection(
        monkeypatch,
        tmp_path,
        [make_prediction()],
    )

    timeline = deepcopy(report["champion_timeline"])

    checksum = timeline.pop("timeline_sha256")

    assert canonical_sha256(timeline) == checksum


def test_no_independent_test_ranking(
    monkeypatch,
    tmp_path,
):
    report = execute_selection(
        monkeypatch,
        tmp_path,
        [make_prediction()],
    )

    assert report["independent_test_used_for_ranking"] is False


def test_no_model_deserialization(
    monkeypatch,
    tmp_path,
):
    report = execute_selection(
        monkeypatch,
        tmp_path,
        [make_prediction()],
    )

    assert report["model_artifacts_deserialized"] is False


def test_no_production_approval(
    monkeypatch,
    tmp_path,
):
    report = execute_selection(
        monkeypatch,
        tmp_path,
        [make_prediction()],
    )

    assert report["production_approval"] is False

    assert report["forecasting_authorized"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["landslide_predictions_generated"] is False


def test_no_automatic_learning(
    monkeypatch,
    tmp_path,
):
    report = execute_selection(
        monkeypatch,
        tmp_path,
        [make_prediction()],
    )

    assert report["automatic_learning_performed"] is False

    assert report["models_retrained"] is False

    assert report["risk_thresholds_adapted"] is False


def test_deterministic_selection(
    monkeypatch,
    tmp_path,
):
    predictions = [
        make_prediction("model_a"),
        make_prediction("model_b"),
    ]

    first = execute_selection(
        monkeypatch,
        tmp_path,
        predictions,
    )

    second = execute_selection(
        monkeypatch,
        tmp_path,
        predictions,
    )

    assert first == second
