"""Unit tests for C3 direct frozen-model inference."""

import gzip
import hashlib
import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from components.c3_forecasting import (
    environmental_model_inference as inference,
)
from components.c3_forecasting.environmental_model_inference import (
    compose_direct_timeline,
    generate_model_predictions,
    index_selected_models,
    load_feature_snapshot,
    load_selected_pipeline,
    persistence_value,
    predict_selected_value,
    validate_feature_vector,
    verify_checksum,
)

ORIGIN = datetime(
    2022,
    1,
    1,
    tzinfo=UTC,
)

FEATURE_NAMES = (
    "sensor::ZONE-A::SM-01::current_usable",
    "sensor::ZONE-A::SM-01::latest_value",
)

DATASET_SHA = "a" * 64

SELECTION_SHA = "b" * 64

TEST_SHA = "c" * 64


class FakePipeline:
    """Small deterministic model for inference tests."""

    n_features_in_ = 2

    def __init__(
        self,
        value=0.02,
    ):
        self.value = value

        self.calls = 0

    def predict(
        self,
        matrix,
    ):
        self.calls += 1

        return np.array(
            [self.value],
            dtype=float,
        )


def make_group(
    *,
    horizon=1800,
    model="persistence",
    strategy="BASELINE",
    status="MEETS_RESEARCH_TEST_SCREEN",
):
    return {
        "zone_id": "ZONE-A",
        "sensor_instance_id": "SM-01",
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "horizon_seconds": horizon,
        "selected_model": model,
        "selected_strategy": strategy,
        "test_status": status,
        "mae": 0.01,
        "rmse": 0.02,
    }


def make_selection(
    **kwargs,
):
    group = make_group(**kwargs)

    return {
        **group,
        "selection_status": "PROVISIONAL_SELECTED",
        "training_target_median": 0.31,
        "selected_artifact_path": None,
        "selected_artifact_sha256": None,
        "production_approval": False,
    }


def make_snapshot(
    values=(1, 0.35),
):
    return {
        "source_id": "HH-RESEARCH",
        "row_id": "feature-row-001",
        "forecast_origin": (ORIGIN.isoformat()),
        "feature_names": FEATURE_NAMES,
        "feature_vector": validate_feature_vector(
            FEATURE_NAMES,
            values,
        ),
        "feature_count": 2,
        "usable_sensor_count": 1,
        "sensor_count": 1,
    }


def make_capability(
    group=None,
):
    if group is None:
        group = make_group()

    return {
        "capability_version": ("environmental-horizon-capability-1.0.0"),
        "data_purpose": "RESEARCH",
        "production_approval": False,
        "parent_dataset_sha256": DATASET_SHA,
        "selection_report_sha256": SELECTION_SHA,
        "source_test_report_sha256": TEST_SHA,
        "planned_horizons_seconds": [group["horizon_seconds"]],
        "sensors": [
            {
                "zone_id": group["zone_id"],
                "sensor_instance_id": group["sensor_instance_id"],
                "family": group["family"],
                "canonical_unit": group["canonical_unit"],
                "horizons": [group],
            }
        ],
    }


def make_thresholds():
    return {
        "threshold_version": ("adaptive-environmental-thresholds-1.0.0"),
        "source_id": "HH-RESEARCH",
        "parent_dataset_sha256": DATASET_SHA,
        "data_purpose": "RESEARCH",
        "production_approval": False,
        "sensors": [],
    }


def make_uncertainty():
    return {
        "calibration_version": ("environmental-uncertainty-1.0.0"),
        "selection_report_sha256": SELECTION_SHA,
        "source_test_report_sha256": TEST_SHA,
        "data_purpose": "RESEARCH",
        "production_approval": False,
        "as_of": ORIGIN.isoformat(),
        "groups": [],
    }


def predict(
    selection=None,
    *,
    persistence=0.35,
    pipeline=None,
):
    if selection is None:
        selection = make_selection()

    return predict_selected_value(
        selection=selection,
        feature_vector=make_snapshot()["feature_vector"],
        persistence=persistence,
        pipeline=pipeline,
    )


def test_feature_vector_created():
    matrix = validate_feature_vector(
        FEATURE_NAMES,
        [1, 0.35],
    )

    assert matrix.shape == (1, 2)

    assert matrix[0, 1] == pytest.approx(0.35)


def test_missing_feature_preserved():
    matrix = validate_feature_vector(
        FEATURE_NAMES,
        [1, None],
    )

    assert np.isnan(matrix[0, 1])


def test_boolean_feature_supported():
    matrix = validate_feature_vector(
        FEATURE_NAMES,
        [True, 0.35],
    )

    assert matrix[0, 0] == 1.0


def test_feature_length_mismatch():
    with pytest.raises(
        ValueError,
        match="length mismatch",
    ):
        validate_feature_vector(
            FEATURE_NAMES,
            [1],
        )


def test_duplicate_features_rejected():
    with pytest.raises(
        ValueError,
        match="Duplicate feature names",
    ):
        validate_feature_vector(
            ["feature", "feature"],
            [1.0, 2.0],
        )


def test_invalid_numeric_feature():
    with pytest.raises(
        ValueError,
        match="Invalid numeric",
    ):
        validate_feature_vector(
            FEATURE_NAMES,
            [1, "0.35"],
        )


def test_infinite_feature_rejected():
    with pytest.raises(
        ValueError,
        match="Infinite forecast feature",
    ):
        validate_feature_vector(
            FEATURE_NAMES,
            [1, float("inf")],
        )


def test_all_features_missing():
    with pytest.raises(
        ValueError,
        match="All forecast features",
    ):
        validate_feature_vector(
            FEATURE_NAMES,
            [None, None],
        )


@pytest.mark.parametrize(
    ("values", "expected"),
    [
        ((1, 0.35), 0.35),
        ((1, 0.0), 0.0),
        ((0, 0.35), None),
        ((1, None), None),
        ((None, 0.35), None),
    ],
)
def test_persistence_from_snapshot(
    values,
    expected,
):
    snapshot = make_snapshot(values)

    result = persistence_value(
        group=make_group(),
        feature_names=FEATURE_NAMES,
        feature_vector=snapshot["feature_vector"],
    )

    assert result == expected


def test_invalid_usability_indicator():
    with pytest.raises(
        ValueError,
        match="usability indicator",
    ):
        persistence_value(
            group=make_group(),
            feature_names=FEATURE_NAMES,
            feature_vector=make_snapshot((2, 0.35))["feature_vector"],
        )


def test_missing_persistence_features():
    with pytest.raises(
        ValueError,
        match="Missing sensor persistence",
    ):
        persistence_value(
            group=make_group(),
            feature_names=(
                "other_feature",
                "another_feature",
            ),
            feature_vector=make_snapshot()["feature_vector"],
        )


def test_persistence_prediction():
    assert predict() == pytest.approx(0.35)


def test_missing_persistence_prediction():
    assert predict(persistence=None) is None


def test_training_median_prediction():
    selection = make_selection(model="training_median")

    assert predict(
        selection,
        persistence=None,
    ) == pytest.approx(0.31)


def test_direct_ml_prediction():
    selection = make_selection(
        model="ridge",
        strategy="ML",
    )

    pipeline = FakePipeline(value=0.42)

    assert predict(
        selection,
        pipeline=pipeline,
    ) == pytest.approx(0.42)


def test_residual_ml_prediction():
    selection = make_selection(
        model="residual_random_forest",
        strategy="ML",
    )

    pipeline = FakePipeline(value=0.02)

    assert predict(
        selection,
        persistence=0.35,
        pipeline=pipeline,
    ) == pytest.approx(0.37)


def test_negative_residual_prediction():
    selection = make_selection(
        model="residual_ridge",
        strategy="ML",
    )

    assert predict(
        selection,
        persistence=0.35,
        pipeline=FakePipeline(value=-0.03),
    ) == pytest.approx(0.32)


def test_residual_missing_persistence():
    selection = make_selection(
        model="residual_ridge",
        strategy="ML",
    )

    pipeline = FakePipeline()

    result = predict(
        selection,
        persistence=None,
        pipeline=pipeline,
    )

    assert result is None

    assert pipeline.calls == 0


def test_nonfinite_model_prediction_rejected():
    selection = make_selection(
        model="ridge",
        strategy="ML",
    )

    with pytest.raises(
        ValueError,
        match="must be finite",
    ):
        predict(
            selection,
            pipeline=FakePipeline(value=float("nan")),
        )


def test_incorrect_model_feature_count():
    selection = make_selection(
        model="ridge",
        strategy="ML",
    )

    pipeline = FakePipeline()

    pipeline.n_features_in_ = 10

    with pytest.raises(
        ValueError,
        match="feature count mismatch",
    ):
        predict(
            selection,
            pipeline=pipeline,
        )


def test_missing_ml_pipeline_rejected():
    selection = make_selection(
        model="ridge",
        strategy="ML",
    )

    with pytest.raises(
        ValueError,
        match="pipeline is required",
    ):
        predict(selection)


def test_abstained_selection():
    selection = make_selection()

    selection["selection_status"] = "ABSTAIN"

    assert predict(selection) is None


def test_model_identity_mismatch():
    selection = make_selection(model="training_median")

    group = make_group()

    with pytest.raises(
        ValueError,
        match="Frozen selection identity mismatch",
    ):
        index_selected_models(
            {"groups": [selection]},
            {("ZONE-A", "SM-01", 1800): group},
        )


def test_model_artifact_trust_required(
    tmp_path,
):
    selection = make_selection(
        model="ridge",
        strategy="ML",
    )

    with pytest.raises(
        PermissionError,
        match="Explicit local model artifact trust",
    ):
        load_selected_pipeline(
            selection,
            experiment_directory=tmp_path,
            trust_local_model_artifacts=False,
        )


def test_verified_artifact_loaded(
    tmp_path,
    monkeypatch,
):
    artifact = tmp_path / "model.joblib"

    artifact.write_bytes(b"test-artifact")

    selection = make_selection(
        model="ridge",
        strategy="ML",
    )

    selection["selected_artifact_path"] = artifact.name

    selection["selected_artifact_sha256"] = hashlib.sha256(artifact.read_bytes()).hexdigest()

    pipeline = FakePipeline()

    def fake_load(path):
        assert path == artifact

        return pipeline

    monkeypatch.setattr(
        inference.joblib,
        "load",
        fake_load,
    )

    result = load_selected_pipeline(
        selection,
        experiment_directory=tmp_path,
        trust_local_model_artifacts=True,
    )

    assert result is pipeline


def test_modified_artifact_checksum(
    tmp_path,
):
    artifact = tmp_path / "model.joblib"

    artifact.write_bytes(b"modified-artifact")

    with pytest.raises(
        ValueError,
        match="checksum mismatch",
    ):
        verify_checksum(
            artifact,
            "a" * 64,
            "Model artifact",
        )


def test_generate_frozen_model_prediction(
    tmp_path,
):
    capability = make_capability()

    predictions, provenance = generate_model_predictions(
        capability=capability,
        selection_report={
            "groups": [make_selection()],
        },
        snapshot=make_snapshot(),
        experiment_directory=tmp_path,
        requested_horizons=[1800],
        trust_local_model_artifacts=False,
    )

    key = (
        "ZONE-A",
        "SM-01",
        1800,
    )

    assert predictions[key] == pytest.approx(0.35)

    assert provenance[key]["persistence_available"] is True

    assert provenance[key]["model_artifact_loaded"] is False


def test_blocked_model_not_executed(
    tmp_path,
):
    group = make_group(status="REVIEW_REQUIRED")

    predictions, _ = generate_model_predictions(
        capability=make_capability(group),
        selection_report={
            "groups": [make_selection(status="REVIEW_REQUIRED")],
        },
        snapshot=make_snapshot(),
        experiment_directory=tmp_path,
        requested_horizons=[1800],
        trust_local_model_artifacts=False,
    )

    assert predictions == {}


def test_direct_timeline_composition():
    report = compose_direct_timeline(
        capability=make_capability(),
        threshold_report=make_thresholds(),
        uncertainty_report=make_uncertainty(),
        snapshot=make_snapshot(),
        predictions={
            (
                "ZONE-A",
                "SM-01",
                1800,
            ): 0.35,
        },
        provenance={},
        requested_horizons=[
            1800,
            3600,
        ],
    )

    assert report["available_forecast_points"] == 1

    assert report["unavailable_forecast_points"] == 1

    first = report["timeline"][0]["sensors"][0]

    second = report["timeline"][1]["sensors"][0]

    assert first["forecast_status"] == ("DIRECT_RESEARCH_PREDICTION")

    assert second["forecast_status"] == ("UNTESTED_HORIZON")

    assert first["target_at"] == (ORIGIN + timedelta(minutes=30)).isoformat()

    assert report["new_forecasts_generated"] is True

    assert report["actual_target_values_used"] is False

    assert report["archived_predictions_used"] is False

    assert report["prospective_forecast"] is False

    assert report["production_approval"] is False


def test_feature_snapshot_without_actual_targets(
    tmp_path,
):
    row = {
        "row_id": "feature-row-001",
        "group_id": "HH-RESEARCH",
        "forecast_origin": ORIGIN.isoformat(),
        "history_start": (ORIGIN - timedelta(days=1)).isoformat(),
        "feature_values": [
            1,
            0.35,
        ],
        "usable_sensor_count": 1,
        "sensor_count": 1,
    }

    feature_path = tmp_path / "feature_rows.jsonl.gz"

    with gzip.open(
        feature_path,
        "wt",
        encoding="utf-8",
    ) as stream:
        stream.write(json.dumps(row) + "\n")

    manifest = {
        "dataset_version": ("environmental-dataset-1.0.0"),
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "future_targets_included": False,
        "production_approval": False,
        "dataset_sha256": DATASET_SHA,
        "group_id": "HH-RESEARCH",
        "feature_file": "feature_rows.jsonl.gz",
        "feature_schema": list(FEATURE_NAMES),
        "feature_count": 2,
    }

    manifest_path = tmp_path / "dataset_manifest.json"

    manifest_path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    snapshot = load_feature_snapshot(
        dataset_directory=tmp_path,
        split_manifest={
            "parent_dataset_sha256": DATASET_SHA,
            "feature_manifest_sha256": (hashlib.sha256(manifest_path.read_bytes()).hexdigest()),
            "parent_feature_file_sha256": (hashlib.sha256(feature_path.read_bytes()).hexdigest()),
        },
        forecast_origin=ORIGIN,
    )

    assert snapshot["feature_count"] == 2

    assert snapshot["row_id"] == ("feature-row-001")

    assert snapshot["feature_vector"][0, 1] == pytest.approx(0.35)


def test_extract_standalone_pipeline():
    pipeline = FakePipeline()

    result = inference.extract_fitted_pipeline(pipeline)

    assert result is pipeline


def test_extract_wrapped_pipeline():
    pipeline = FakePipeline()

    artifact = {
        "pipeline": pipeline,
        "model_name": "residual_ridge",
        "feature_count": 2,
    }

    result = inference.extract_fitted_pipeline(artifact)

    assert result is pipeline


def test_extract_unambiguous_legacy_estimator():
    pipeline = FakePipeline()

    artifact = {
        "model": pipeline,
        "metadata": {"version": "1.0"},
    }

    result = inference.extract_fitted_pipeline(artifact)

    assert result is pipeline


def test_invalid_named_pipeline_rejected():
    artifact = {
        "pipeline": None,
        "model": FakePipeline(),
    }

    with pytest.raises(
        ValueError,
        match="Stored pipeline does not support prediction",
    ):
        inference.extract_fitted_pipeline(artifact)


def test_artifact_without_pipeline_rejected():
    artifact = {
        "model_name": "ridge",
        "feature_count": 2,
    }

    with pytest.raises(
        ValueError,
        match="No fitted pipeline",
    ):
        inference.extract_fitted_pipeline(artifact)


def test_ambiguous_model_artifact_rejected():
    artifact = {
        "model_a": FakePipeline(),
        "model_b": FakePipeline(),
    }

    with pytest.raises(
        ValueError,
        match="Multiple prediction pipelines",
    ):
        inference.extract_fitted_pipeline(artifact)


def test_unsupported_artifact_structure():
    with pytest.raises(
        ValueError,
        match="Unsupported model artifact",
    ):
        inference.extract_fitted_pipeline(["invalid-artifact"])


def test_verified_wrapped_artifact_loaded(
    tmp_path,
    monkeypatch,
):
    artifact_path = tmp_path / "model.joblib"

    artifact_path.write_bytes(b"wrapped-test-model")

    pipeline = FakePipeline(value=0.02)

    selection = make_selection(
        model="residual_ridge",
        strategy="ML",
    )

    selection["selected_artifact_path"] = artifact_path.name

    selection["selected_artifact_sha256"] = hashlib.sha256(artifact_path.read_bytes()).hexdigest()

    def fake_load(path):
        assert path == artifact_path

        return {
            "pipeline": pipeline,
            "model_name": "residual_ridge",
        }

    monkeypatch.setattr(
        inference.joblib,
        "load",
        fake_load,
    )

    loaded_pipeline = load_selected_pipeline(
        selection,
        experiment_directory=tmp_path,
        trust_local_model_artifacts=True,
    )

    assert loaded_pipeline is pipeline

    prediction = predict_selected_value(
        selection=selection,
        feature_vector=make_snapshot()["feature_vector"],
        persistence=0.35,
        pipeline=loaded_pipeline,
    )

    assert prediction == pytest.approx(0.37)
