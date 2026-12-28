"""Tests for development-only live landslide inference."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError
from test_c3_landslide_dataset_builder import (
    make_documents,
    make_feature_snapshot,
)
from test_c3_landslide_ml_training import (
    make_ml_config,
    make_training_rows,
    make_validation_rows,
)

from components.c3_forecasting.landslide_dataset_builder import (
    build_landslide_training_dataset,
)
from components.c3_forecasting.landslide_dataset_splitter import (
    LandslideSplitPolicy,
    build_landslide_split_report,
)
from components.c3_forecasting.landslide_independent_evaluator import (
    LandslideEvaluationConfig,
    fit_sigmoid_calibrator,
    run_landslide_independent_evaluation,
)
from components.c3_forecasting.landslide_live_inference import (
    LandslideInferenceConfig,
    assess_feature_compatibility,
    assess_temporal_readiness,
    build_landslide_inference_report,
    index_zone_features,
    load_landslide_inference_config,
    make_forecast_window,
    parse_timestamp,
    predict_window_scores,
    snapshot_configuration,
    validate_horizons,
    verify_evaluation_report,
)
from components.c3_forecasting.landslide_ml_training import (
    build_feature_matrix,
    build_label_vector,
    predict_positive_scores,
    run_landslide_training,
    train_classification_group,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

ORIGIN = datetime(
    2026,
    12,
    28,
    10,
    0,
    tzinfo=UTC,
)


def seal_document(
    document,
    checksum_field,
):
    document.pop(
        checksum_field,
        None,
    )

    document[checksum_field] = canonical_sha256(document)


def make_inference_config():
    return LandslideInferenceConfig(
        minimum_available_feature_fraction=0.5,
    )


@pytest.fixture
def feature_contract(tmp_path):
    snapshot = make_feature_snapshot(
        features={
            "rainfall": 25.0,
            "soil_moisture": 0.65,
        }
    )

    dataset = build_landslide_training_dataset(
        **make_documents(
            tmp_path,
            snapshots=[snapshot],
        )
    )

    contract = dataset["examples"][0]["group_contract"]

    return (
        snapshot,
        snapshot["zone_feature_rows"][0],
        contract,
    )


@pytest.fixture
def empty_pipeline(tmp_path):
    snapshot = make_feature_snapshot(include_zone=False)

    snapshot["snapshot_version"] = "live-cross-sensor-snapshot-1.0.0"

    snapshot["cross_sensor_features_generated"] = False

    seal_document(
        snapshot,
        "snapshot_sha256",
    )

    dataset = build_landslide_training_dataset(
        **make_documents(
            tmp_path,
            snapshots=[snapshot],
        )
    )

    split_report = build_landslide_split_report(
        dataset=dataset,
        policy=LandslideSplitPolicy(),
    )

    training_report, training_path = run_landslide_training(
        dataset=dataset,
        split_report=split_report,
        config=make_ml_config(),
        output_root=tmp_path / "models",
        acknowledge_development_training=True,
    )

    evaluation_path = training_path.parent / "independent_evaluation.json"

    evaluation_report = run_landslide_independent_evaluation(
        dataset=dataset,
        split_report=split_report,
        training_report_path=training_path,
        config=LandslideEvaluationConfig(),
        output_path=evaluation_path,
    )

    return {
        "snapshot": snapshot,
        "dataset": dataset,
        "split_report": split_report,
        "training_report": training_report,
        "evaluation_report": evaluation_report,
        "run_directory": training_path.parent,
    }


def make_temporal_documents(
    origin=ORIGIN,
):
    snapshot = {
        "forecast_origin": origin.isoformat(),
        "history_start": (origin - timedelta(days=7)).isoformat(),
    }

    dataset = {
        "dataset_as_of": (origin - timedelta(days=3)).isoformat(),
    }

    training_report = {
        "created_at": (origin - timedelta(days=2)).isoformat(),
    }

    evaluation_report = {
        "created_at": (origin - timedelta(days=1)).isoformat(),
    }

    return {
        "snapshot": snapshot,
        "dataset": dataset,
        "training_report": training_report,
        "evaluation_report": evaluation_report,
    }


def test_default_inference_configuration():
    config = load_landslide_inference_config()

    assert config.timezone == ("Asia/Colombo")

    assert config.maximum_snapshot_age_seconds == 3600

    assert config.minimum_available_feature_fraction == 0.8


@pytest.mark.parametrize(
    "value",
    [
        0.0,
        -0.1,
        1.1,
    ],
)
def test_invalid_feature_availability_policy(value):
    with pytest.raises(ValidationError):
        LandslideInferenceConfig(
            minimum_available_feature_fraction=value,
        )


def test_invalid_timezone():
    with pytest.raises(ValidationError):
        LandslideInferenceConfig(
            timezone="Invalid/Timezone",
        )


def test_dynamic_horizons():
    assert validate_horizons(
        [
            86400,
            1800,
            31536000,
            86400,
        ]
    ) == [
        1800,
        86400,
        31536000,
    ]


@pytest.mark.parametrize(
    "horizon",
    [
        0,
        -1,
        True,
        1.5,
        "3600",
    ],
)
def test_invalid_horizon(horizon):
    with pytest.raises(ValueError):
        validate_horizons([horizon])


def test_timezone_aware_timestamp():
    timestamp = parse_timestamp("2026-12-28T15:30:00+05:30")

    assert timestamp == ORIGIN


def test_naive_timestamp_rejected():
    with pytest.raises(ValueError):
        parse_timestamp("2026-12-28T10:00:00")


def test_existing_dataset_group_contract(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert assessment["compatible"]

    assert assessment["feature_count"] == 2

    assert assessment["available_feature_fraction"] == 1.0


def test_snapshot_configuration_identity(
    feature_contract,
):
    snapshot, _, contract = feature_contract

    assert snapshot_configuration(snapshot) == contract["feature_configuration"]


def test_configuration_mismatch(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    snapshot = deepcopy(snapshot)

    snapshot["feature_config_sha256"] = "f" * 64

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert not assessment["compatible"]

    assert "FEATURE_CONFIGURATION_MISMATCH" in assessment["reasons"]


def test_feature_schema_mismatch(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    zone_row = deepcopy(zone_row)

    zone_row["feature_schema_sha256"] = "f" * 64

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert not assessment["compatible"]

    assert "FEATURE_SCHEMA_MISMATCH" in assessment["reasons"]


def test_source_origin_mismatch(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    contract = deepcopy(contract)

    contract["source_origin"] = "DIFFERENT_SOURCE"

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert "SOURCE_ORIGIN_MISMATCH" in assessment["reasons"]


def test_missing_feature_field(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    zone_row = deepcopy(zone_row)

    zone_row["features"].pop("rainfall")

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert not assessment["compatible"]

    assert "REQUIRED_FEATURE_FIELDS_MISSING" in assessment["reasons"]


def test_explicit_missing_value_preserved(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    zone_row = deepcopy(zone_row)

    zone_row["features"]["rainfall"] = None

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert assessment["compatible"]

    assert assessment["features"]["rainfall"] is None

    assert assessment["available_feature_fraction"] == 0.5


def test_zero_feature_is_available(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    zone_row = deepcopy(zone_row)

    zone_row["features"]["rainfall"] = 0.0

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert assessment["compatible"]

    assert assessment["features"]["rainfall"] == 0.0


def test_all_features_missing(
    feature_contract,
):
    snapshot, zone_row, contract = feature_contract

    zone_row = deepcopy(zone_row)

    zone_row["features"] = {
        "rainfall": None,
        "soil_moisture": None,
    }

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert not assessment["compatible"]

    assert "INSUFFICIENT_FEATURE_AVAILABILITY" in assessment["reasons"]


@pytest.mark.parametrize(
    "value",
    [
        True,
        "25.0",
        float("nan"),
        float("inf"),
    ],
)
def test_invalid_live_feature(
    feature_contract,
    value,
):
    snapshot, zone_row, contract = feature_contract

    zone_row = deepcopy(zone_row)

    zone_row["features"]["rainfall"] = value

    assessment = assess_feature_compatibility(
        snapshot=snapshot,
        zone_row=zone_row,
        group_contract=contract,
        config=make_inference_config(),
    )

    assert not assessment["compatible"]

    assert "INVALID_FEATURE_VALUES" in assessment["reasons"]


def test_duplicate_zone_rows():
    snapshot = {
        "zone_feature_rows": [
            {"zone_id": "ZONE-A"},
            {"zone_id": "ZONE-A"},
        ]
    }

    with pytest.raises(
        ValueError,
        match="Duplicate",
    ):
        index_zone_features(snapshot)


def test_valid_temporal_readiness():
    reasons = assess_temporal_readiness(
        **make_temporal_documents(),
        as_of=ORIGIN,
        config=make_inference_config(),
    )

    assert reasons == []


def test_stale_snapshot():
    reasons = assess_temporal_readiness(
        **make_temporal_documents(),
        as_of=(ORIGIN + timedelta(hours=2)),
        config=make_inference_config(),
    )

    assert "STALE_LIVE_SNAPSHOT" in reasons


def test_future_snapshot():
    reasons = assess_temporal_readiness(
        **make_temporal_documents(),
        as_of=(ORIGIN - timedelta(hours=1)),
        config=make_inference_config(),
    )

    assert "FUTURE_SNAPSHOT_ORIGIN" in reasons


def test_future_evaluation_blocked():
    documents = make_temporal_documents()

    documents["evaluation_report"]["created_at"] = (ORIGIN + timedelta(days=1)).isoformat()

    reasons = assess_temporal_readiness(
        **documents,
        as_of=ORIGIN,
        config=make_inference_config(),
    )

    assert "EVALUATION_AFTER_FORECAST_ORIGIN" in reasons


def test_future_training_blocked():
    documents = make_temporal_documents()

    documents["training_report"]["created_at"] = (ORIGIN + timedelta(days=1)).isoformat()

    reasons = assess_temporal_readiness(
        **documents,
        as_of=ORIGIN,
        config=make_inference_config(),
    )

    assert "TRAINING_AFTER_FORECAST_ORIGIN" in reasons


def test_future_dataset_evidence_blocked():
    documents = make_temporal_documents()

    documents["dataset"]["dataset_as_of"] = (ORIGIN + timedelta(days=1)).isoformat()

    reasons = assess_temporal_readiness(
        **documents,
        as_of=ORIGIN,
        config=make_inference_config(),
    )

    assert "DATASET_EVIDENCE_AFTER_FORECAST_ORIGIN" in reasons


def test_invalid_history_boundary():
    documents = make_temporal_documents()

    documents["snapshot"]["history_start"] = ORIGIN.isoformat()

    reasons = assess_temporal_readiness(
        **documents,
        as_of=ORIGIN,
        config=make_inference_config(),
    )

    assert "INVALID_FEATURE_HISTORY_BOUNDARY" in reasons


def test_exact_future_window():
    window = make_forecast_window(
        zone_id="ZONE-A",
        horizon_seconds=86400,
        origin=ORIGIN,
        timezone="Asia/Colombo",
    )

    assert window["target_at"] == (ORIGIN + timedelta(days=1)).isoformat()

    assert window["target_local_date"] == ("2026-12-29")

    assert window["window_start_inclusive"] is True

    assert window["window_end_inclusive"] is False


def test_dynamic_longer_window():
    window = make_forecast_window(
        zone_id="ZONE-A",
        horizon_seconds=31536000,
        origin=ORIGIN,
        timezone="Asia/Colombo",
    )

    assert window["target_at"] == (ORIGIN + timedelta(days=365)).isoformat()


def test_real_classifier_live_prediction():
    feature_names = [
        "rainfall",
        "soil_moisture",
    ]

    training_rows = make_training_rows()

    validation_rows = make_validation_rows()

    _, estimator = train_classification_group(
        training_rows=training_rows,
        validation_rows=validation_rows,
        feature_names=feature_names,
        config=make_ml_config(),
    )

    assert estimator is not None

    validation_scores = predict_positive_scores(
        estimator,
        build_feature_matrix(
            validation_rows,
            feature_names,
        ),
    )

    calibration = fit_sigmoid_calibrator(
        validation_labels=build_label_vector(validation_rows),
        validation_scores=validation_scores,
        config=LandslideEvaluationConfig(
            minimum_calibration_examples=4,
            minimum_calibration_examples_per_class=2,
        ),
    )

    assert calibration["fitted"]

    assessment = {
        "compatible": True,
        "feature_names": feature_names,
        "features": {
            "rainfall": 40.0,
            "soil_moisture": 0.85,
        },
    }

    raw_score, calibrated_score = predict_window_scores(
        estimator=estimator,
        feature_compatibility=assessment,
        calibration=calibration,
    )

    assert 0.0 <= raw_score <= 1.0

    assert 0.0 <= calibrated_score <= 1.0


def test_incompatible_prediction_rejected():
    with pytest.raises(
        ValueError,
        match="Incompatible",
    ):
        predict_window_scores(
            estimator=None,
            feature_compatibility={
                "compatible": False,
            },
            calibration={},
        )


def test_verified_evaluation_chain(
    empty_pipeline,
):
    verify_evaluation_report(
        evaluation_report=(empty_pipeline["evaluation_report"]),
        training_report=(empty_pipeline["training_report"]),
        split_report=(empty_pipeline["split_report"]),
        dataset=empty_pipeline["dataset"],
    )


def test_modified_evaluation_rejected(
    empty_pipeline,
):
    modified = deepcopy(empty_pipeline["evaluation_report"])

    modified["evaluated_candidate_count"] = 100

    with pytest.raises(
        ValueError,
        match="checksum",
    ):
        verify_evaluation_report(
            evaluation_report=modified,
            training_report=(empty_pipeline["training_report"]),
            split_report=(empty_pipeline["split_report"]),
            dataset=empty_pipeline["dataset"],
        )


def test_empty_live_inference(
    empty_pipeline,
):
    report = build_landslide_inference_report(
        **empty_pipeline,
        config=make_inference_config(),
        as_of=datetime.now(UTC),
        requested_horizons=[
            1800,
            86400,
        ],
    )

    assert report["status"] == ("NO_EVALUATED_LANDSLIDE_MODELS")

    assert report["loaded_model_count"] == 0

    assert report["available_forecast_count"] == 0

    assert report["maximum_available_horizon_seconds"] is None

    assert not report["development_scores_generated"]


def test_inference_report_checksum(
    empty_pipeline,
):
    report = build_landslide_inference_report(
        **empty_pipeline,
        config=make_inference_config(),
        as_of=datetime.now(UTC),
    )

    checksum = report.pop("inference_report_sha256")

    assert checksum == canonical_sha256(report)


def test_inference_preserves_inputs(
    empty_pipeline,
):
    original_snapshot = deepcopy(empty_pipeline["snapshot"])

    original_evaluation = deepcopy(empty_pipeline["evaluation_report"])

    build_landslide_inference_report(
        **empty_pipeline,
        config=make_inference_config(),
        as_of=datetime.now(UTC),
    )

    assert empty_pipeline["snapshot"] == original_snapshot

    assert empty_pipeline["evaluation_report"] == original_evaluation


def test_no_production_authorization(
    empty_pipeline,
):
    report = build_landslide_inference_report(
        **empty_pipeline,
        config=make_inference_config(),
        as_of=datetime.now(UTC),
    )

    assert report["production_approval"] is False

    assert report["automatic_warning_authorized"] is False

    assert report["field_probability_verified"] is False

    assert report["operational_landslide_predictions_authorized"] is False

    assert report["extrapolation_performed"] is False

    assert report["interpolation_performed"] is False
