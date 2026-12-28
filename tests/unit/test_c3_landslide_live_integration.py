"""End-to-end development landslide classification integration tests."""

from copy import deepcopy
from datetime import timedelta

import numpy as np
import pytest
from test_c3_landslide_dataset_builder import make_feature_snapshot
from test_c3_landslide_dataset_splitter import (
    make_balanced_dataset,
    reseal_dataset,
)
from test_c3_landslide_ml_training import (
    make_ml_config,
    make_split_policy,
)

from components.c3_forecasting.landslide_dataset_splitter import (
    build_landslide_split_report,
)
from components.c3_forecasting.landslide_independent_evaluator import (
    LandslideEvaluationConfig,
    apply_sigmoid_calibrator,
    run_landslide_independent_evaluation,
)
from components.c3_forecasting.landslide_live_inference import (
    LandslideInferenceConfig,
    build_landslide_inference_report,
    parse_timestamp,
)
from components.c3_forecasting.landslide_ml_training import (
    run_landslide_training,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


def seal_document(
    document,
    checksum_field,
):
    """Recalculate a controlled test document checksum."""

    document.pop(
        checksum_field,
        None,
    )

    document[checksum_field] = canonical_sha256(document)


@pytest.fixture
def complete_landslide_pipeline(tmp_path):
    """Build a complete controlled model-to-snapshot pipeline."""

    dataset = make_balanced_dataset(tmp_path)

    # Deliberately separable synthetic test features.
    # These values are not real environmental observations.
    # They exist only to verify the complete software pipeline.

    for example in dataset["examples"]:
        label = example["candidate_label"]

        for feature_name, value in example["features"].items():
            if value is not None:
                example["features"][feature_name] = 0.10 if label == 0 else 0.90

    resealed = reseal_dataset(dataset)

    if resealed is not None:
        dataset = resealed

    split_report = build_landslide_split_report(
        dataset=dataset,
        policy=make_split_policy(),
    )

    assert split_report["eligible_candidate_group_count"] > 0

    training_report, training_path = run_landslide_training(
        dataset=dataset,
        split_report=split_report,
        config=make_ml_config(),
        output_root=tmp_path / "models",
        acknowledge_development_training=True,
        confirmed_dataset_sha256=(dataset["dataset_sha256"]),
    )

    assert training_report["selected_candidate_count"] > 0

    # Reduced evidence requirements are for controlled testing.
    # The actual development evaluation configuration is unchanged.

    evaluation_config = LandslideEvaluationConfig(
        minimum_test_examples=2,
        minimum_test_examples_per_class=1,
        minimum_calibration_examples=2,
        minimum_calibration_examples_per_class=1,
    )

    evaluation_path = training_path.parent / "independent_evaluation.json"

    evaluation_report = run_landslide_independent_evaluation(
        dataset=dataset,
        split_report=split_report,
        training_report_path=training_path,
        config=evaluation_config,
        output_path=evaluation_path,
        trust_local_models=True,
    )

    passed_groups = [
        group
        for group in evaluation_report["groups"]
        if group["evaluation"]["evaluation_policy_passed"] and group["calibration"]["fitted"]
    ]

    assert passed_groups

    evaluated_group = passed_groups[0]

    contract = evaluated_group["group_contract"]

    horizon = contract["horizon_seconds"]

    zone_id = contract["zone_id"]

    # The live forecast origin must follow all model evidence.

    origin = max(
        parse_timestamp(dataset["dataset_as_of"]),
        parse_timestamp(training_report["created_at"]),
        parse_timestamp(evaluation_report["created_at"]),
    ) + timedelta(seconds=1)

    live_features = {name: 0.85 for name in contract["feature_names"]}

    snapshot = make_feature_snapshot(
        origin=origin,
        features=live_features,
    )

    snapshot["snapshot_version"] = "live-cross-sensor-snapshot-1.0.0"

    snapshot["source_origin"] = contract["source_origin"]

    snapshot["forecast_origin"] = origin.isoformat()

    snapshot["history_start"] = (origin - timedelta(days=7)).isoformat()

    snapshot["cross_sensor_features_generated"] = True

    snapshot.update(contract["feature_configuration"])

    zone_row = snapshot["zone_feature_rows"][0]

    zone_row["zone_id"] = zone_id

    zone_row["source_origin"] = contract["source_origin"]

    zone_row["forecast_origin"] = origin.isoformat()

    zone_row["feature_schema_sha256"] = contract["feature_schema_sha256"]

    seal_document(
        snapshot,
        "snapshot_sha256",
    )

    arguments = {
        "snapshot": snapshot,
        "dataset": dataset,
        "split_report": split_report,
        "training_report": training_report,
        "evaluation_report": evaluation_report,
        "run_directory": training_path.parent,
        "config": LandslideInferenceConfig(),
        "as_of": origin,
        "requested_horizons": [horizon],
        "trust_local_models": True,
    }

    return {
        "arguments": arguments,
        "zone_id": zone_id,
        "horizon": horizon,
        "origin": origin,
        "evaluated_group": evaluated_group,
    }


def execute_inference(
    pipeline,
    **overrides,
):
    """Execute the complete inference chain."""

    arguments = dict(pipeline["arguments"])

    arguments.update(overrides)

    return build_landslide_inference_report(**arguments)


def available_windows(report):
    """Return generated development forecast windows."""

    return [
        window
        for window in report["forecast_windows"]
        if window["status"] == "DEVELOPMENT_SCORE_AVAILABLE"
    ]


def test_complete_saved_model_live_inference(
    complete_landslide_pipeline,
):
    report = execute_inference(complete_landslide_pipeline)

    assert report["status"] == ("DEVELOPMENT_LANDSLIDE_SCORES_AVAILABLE")

    assert report["loaded_model_count"] > 0

    assert report["available_forecast_count"] > 0

    assert report["development_scores_generated"] is True

    window = available_windows(report)[0]

    assert 0.0 <= window["raw_development_score"] <= 1.0

    assert 0.0 <= window["calibrated_development_score"] <= 1.0


def test_frozen_calibrator_reused(
    complete_landslide_pipeline,
):
    report = execute_inference(complete_landslide_pipeline)

    expected_group = complete_landslide_pipeline["evaluated_group"]

    window = next(
        item for item in available_windows(report) if item["group_id"] == expected_group["group_id"]
    )

    expected_score = apply_sigmoid_calibrator(
        np.array([window["raw_development_score"]]),
        expected_group["calibration"],
    )[0]

    assert window["calibrated_development_score"] == pytest.approx(expected_score)

    assert window["calibration_sha256"] == expected_group["calibration"]["calibration_sha256"]


def test_live_prediction_provenance(
    complete_landslide_pipeline,
):
    report = execute_inference(complete_landslide_pipeline)

    group = complete_landslide_pipeline["evaluated_group"]

    arguments = complete_landslide_pipeline["arguments"]

    window = next(
        item for item in available_windows(report) if item["group_id"] == group["group_id"]
    )

    assert window["artifact_sha256"] == (group["artifact_sha256"])

    assert window["manifest_sha256"] == (group["manifest_sha256"])

    assert window["snapshot_sha256"] == (arguments["snapshot"]["snapshot_sha256"])

    assert (
        window["parent_evaluation_report_sha256"]
        == arguments["evaluation_report"]["evaluation_report_sha256"]
    )


def test_live_prediction_forecast_identity(
    complete_landslide_pipeline,
):
    report = execute_inference(complete_landslide_pipeline)

    for window in available_windows(report):
        payload = deepcopy(window)

        checksum = payload.pop("forecast_window_sha256")

        assert checksum == (canonical_sha256(payload))


def test_live_prediction_target_boundary(
    complete_landslide_pipeline,
):
    report = execute_inference(complete_landslide_pipeline)

    origin = complete_landslide_pipeline["origin"]

    for window in available_windows(report):
        target = parse_timestamp(window["target_at"])

        assert target == (origin + timedelta(seconds=window["horizon_seconds"]))

        assert window["window_start_inclusive"] is True

        assert window["window_end_inclusive"] is False


def test_unsupported_longer_horizon(
    complete_landslide_pipeline,
):
    arguments = complete_landslide_pipeline["arguments"]

    horizon = complete_landslide_pipeline["horizon"]

    existing_horizons = [
        group["group_contract"]["horizon_seconds"]
        for group in arguments["evaluation_report"]["groups"]
    ]

    unsupported = max(existing_horizons) + 1

    report = execute_inference(
        complete_landslide_pipeline,
        requested_horizons=[
            horizon,
            unsupported,
        ],
    )

    assert horizon in report["available_horizons_seconds"]

    assert unsupported not in report["available_horizons_seconds"]

    unsupported_windows = [
        window for window in report["forecast_windows"] if window["horizon_seconds"] == unsupported
    ]

    assert unsupported_windows

    for window in unsupported_windows:
        assert window["status"] == ("UNSUPPORTED_HORIZON")

        assert window["raw_development_score"] is None

        assert window["calibrated_development_score"] is None


def test_explicit_model_trust_required(
    complete_landslide_pipeline,
):
    report = execute_inference(
        complete_landslide_pipeline,
        trust_local_models=False,
    )

    assert report["loaded_model_count"] == 0

    assert report["available_forecast_count"] == 0

    assert any(
        "EXPLICIT_LOCAL_MODEL_TRUST_REQUIRED" in window["reasons"]
        for window in report["forecast_windows"]
    )


def test_configuration_change_blocks_prediction(
    complete_landslide_pipeline,
):
    snapshot = deepcopy(complete_landslide_pipeline["arguments"]["snapshot"])

    snapshot["registry_sha256"] = "f" * 64

    seal_document(
        snapshot,
        "snapshot_sha256",
    )

    report = execute_inference(
        complete_landslide_pipeline,
        snapshot=snapshot,
    )

    assert report["available_forecast_count"] == 0

    assert report["loaded_model_count"] == 0

    assert any(
        "FEATURE_CONFIGURATION_MISMATCH" in window["reasons"]
        for window in report["forecast_windows"]
    )


def test_stale_live_snapshot_blocks_prediction(
    complete_landslide_pipeline,
):
    origin = complete_landslide_pipeline["origin"]

    report = execute_inference(
        complete_landslide_pipeline,
        as_of=origin + timedelta(hours=2),
    )

    assert "STALE_LIVE_SNAPSHOT" in report["blockers"]

    assert report["available_forecast_count"] == 0

    assert report["loaded_model_count"] == 0


def test_expired_window_blocks_prediction(
    complete_landslide_pipeline,
):
    origin = complete_landslide_pipeline["origin"]

    horizon = complete_landslide_pipeline["horizon"]

    config = LandslideInferenceConfig(maximum_snapshot_age_seconds=(horizon + 60))

    report = execute_inference(
        complete_landslide_pipeline,
        config=config,
        as_of=origin + timedelta(seconds=horizon),
    )

    assert "STALE_LIVE_SNAPSHOT" not in report["blockers"]

    assert report["available_forecast_count"] == 0

    assert report["loaded_model_count"] == 0

    assert any(
        window["status"] == "EXPIRED_FORECAST_WINDOW" for window in report["forecast_windows"]
    )


def test_modified_saved_model_rejected(
    complete_landslide_pipeline,
):
    arguments = complete_landslide_pipeline["arguments"]

    expected_group = complete_landslide_pipeline["evaluated_group"]

    artifact = next(
        item
        for item in arguments["training_report"]["artifacts"]
        if item["group_id"] == expected_group["group_id"]
    )

    artifact_path = arguments["run_directory"] / artifact["artifact_path"]

    # Only a temporary test artifact is modified.

    artifact_path.write_bytes(b"modified-test-artifact")

    with pytest.raises(
        ValueError,
        match="checksum",
    ):
        execute_inference(complete_landslide_pipeline)


def test_repeatable_live_forecast_identity(
    complete_landslide_pipeline,
):
    first = execute_inference(complete_landslide_pipeline)

    second = execute_inference(complete_landslide_pipeline)

    assert first == second


def test_no_automatic_production_approval(
    complete_landslide_pipeline,
):
    report = execute_inference(complete_landslide_pipeline)

    assert report["development_scores_generated"] is True

    assert report["models_retrained"] is False

    assert report["field_probability_verified"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["production_approval"] is False
