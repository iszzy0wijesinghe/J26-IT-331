"""Tests for landslide calibration and independent evaluation."""

import json
from copy import deepcopy

import numpy as np
import pytest
from pydantic import ValidationError
from test_c3_landslide_dataset_splitter import (
    make_balanced_dataset,
    reseal_dataset,
)
from test_c3_landslide_ml_training import (
    make_split_policy,
)

from components.c3_forecasting.landslide_dataset_splitter import (
    LandslideSplitPolicy,
    build_landslide_split_report,
)
from components.c3_forecasting.landslide_independent_evaluator import (
    LandslideEvaluationConfig,
    apply_sigmoid_calibrator,
    evaluate_test_partition,
    fit_sigmoid_calibrator,
    load_landslide_evaluation_config,
    run_landslide_independent_evaluation,
    scores_to_logits,
    verify_document_checksum,
    verify_training_report,
)
from components.c3_forecasting.landslide_ml_training import (
    LandslideMLConfig,
    run_landslide_training,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)


def make_policy():
    return LandslideEvaluationConfig(
        minimum_test_examples=2,
        minimum_test_examples_per_class=1,
        minimum_calibration_examples=2,
        minimum_calibration_examples_per_class=1,
    )


def make_calibration():
    return {
        "method": "sigmoid_logit",
        "fitted": True,
        "coefficient": 1.0,
        "intercept": 0.0,
        "probability_clip": 0.000001,
    }


@pytest.fixture
def selected_training_run(tmp_path):
    dataset = make_balanced_dataset(tmp_path)

    # Controlled synthetic separability for testing.
    # These values are not real landslide observations.

    for row in dataset["examples"]:
        label = row["candidate_label"]

        row["features"] = {
            name: (float(label) if value is not None else None)
            for name, value in row["features"].items()
        }

    resealed = reseal_dataset(dataset)

    if resealed is not None:
        dataset = resealed

    split_report = build_landslide_split_report(
        dataset=dataset,
        policy=make_split_policy(),
    )

    training_report, report_path = run_landslide_training(
        dataset=dataset,
        split_report=split_report,
        config=LandslideMLConfig(candidate_models=("logistic_regression",)),
        output_root=tmp_path / "models",
        acknowledge_development_training=True,
        confirmed_dataset_sha256=(dataset["dataset_sha256"]),
    )

    assert training_report["selected_candidate_count"] > 0

    return (
        dataset,
        split_report,
        training_report,
        report_path,
    )


def test_default_evaluation_configuration():
    config = load_landslide_evaluation_config()

    assert config.minimum_test_examples == 30

    assert config.minimum_calibration_examples == 50


def test_invalid_calibration_clip():
    with pytest.raises(ValidationError):
        LandslideEvaluationConfig(calibration_probability_clip=0.5)


def test_logit_conversion():
    logits = scores_to_logits(
        np.array([0.25, 0.50, 0.75]),
        0.000001,
    )

    assert logits[1] == pytest.approx(0.0)

    assert logits[0] == pytest.approx(-logits[2])


def test_zero_and_one_scores_remain_finite():
    logits = scores_to_logits(
        np.array([0.0, 1.0]),
        0.000001,
    )

    assert np.all(np.isfinite(logits))


@pytest.mark.parametrize(
    "value",
    [
        -0.1,
        1.1,
        float("nan"),
        float("inf"),
    ],
)
def test_invalid_calibration_scores(value):
    with pytest.raises(ValueError):
        scores_to_logits(
            np.array([0.5, value]),
            0.000001,
        )


def test_sigmoid_calibration():
    result = fit_sigmoid_calibrator(
        validation_labels=np.array([0, 0, 1, 1]),
        validation_scores=np.array([0.10, 0.20, 0.80, 0.90]),
        config=make_policy(),
    )

    assert result["fitted"]

    assert result["status"] == ("CALIBRATED")

    assert result["coefficient"] > 0.0

    assert not result["independent_test_used_for_calibration"]


def test_insufficient_calibration_examples():
    result = fit_sigmoid_calibrator(
        validation_labels=np.array([0, 1]),
        validation_scores=np.array([0.20, 0.80]),
        config=LandslideEvaluationConfig(),
    )

    assert not result["fitted"]

    assert result["status"] == ("INSUFFICIENT_CALIBRATION_EXAMPLES")


def test_insufficient_calibration_class_examples():
    result = fit_sigmoid_calibrator(
        validation_labels=np.array([0, 0, 0, 0]),
        validation_scores=np.array([0.10, 0.20, 0.30, 0.40]),
        config=make_policy(),
    )

    assert not result["fitted"]

    assert result["status"] == ("INSUFFICIENT_CALIBRATION_CLASS_EXAMPLES")


def test_constant_calibration_scores():
    result = fit_sigmoid_calibrator(
        validation_labels=np.array([0, 0, 1, 1]),
        validation_scores=np.array([0.5, 0.5, 0.5, 0.5]),
        config=make_policy(),
    )

    assert result["status"] == ("INSUFFICIENT_SCORE_VARIATION")


def test_calibration_application():
    values = np.array([0.20, 0.50, 0.80])

    calibrated = apply_sigmoid_calibrator(
        values,
        make_calibration(),
    )

    assert np.allclose(
        calibrated,
        values,
    )


def test_unavailable_calibration_rejected():
    with pytest.raises(
        ValueError,
        match="unavailable",
    ):
        apply_sigmoid_calibrator(
            np.array([0.5]),
            {
                "fitted": False,
            },
        )


def test_invalid_calibration_slope():
    calibration = make_calibration()

    calibration["coefficient"] = -1.0

    with pytest.raises(
        ValueError,
        match="Invalid calibration parameters",
    ):
        apply_sigmoid_calibrator(
            np.array([0.5]),
            calibration,
        )


def test_calibration_does_not_modify_scores():
    scores = np.array([0.10, 0.20, 0.80, 0.90])

    original = scores.copy()

    apply_sigmoid_calibrator(
        scores,
        make_calibration(),
    )

    assert np.array_equal(
        scores,
        original,
    )


def test_successful_independent_evaluation():
    result = evaluate_test_partition(
        labels=np.array([0, 1, 0, 1]),
        raw_scores=np.array([0.10, 0.90, 0.20, 0.80]),
        calibration=make_calibration(),
        training_frequency=0.5,
        config=make_policy(),
    )

    assert result["evaluation_policy_passed"]

    assert result["independent_test_evaluated"]

    assert result["raw_metrics"]["roc_auc"] == 1.0


def test_poor_independent_model_rejected():
    result = evaluate_test_partition(
        labels=np.array([0, 1, 0, 1]),
        raw_scores=np.array([0.90, 0.10, 0.80, 0.20]),
        calibration=make_calibration(),
        training_frequency=0.5,
        config=make_policy(),
    )

    assert not result["evaluation_policy_passed"]

    assert "RAW_MODEL_BASELINE_IMPROVEMENT_FAILED" in result["review_reasons"]


def test_missing_calibration_blocks_policy():
    result = evaluate_test_partition(
        labels=np.array([0, 1]),
        raw_scores=np.array([0.10, 0.90]),
        calibration={
            "fitted": False,
        },
        training_frequency=0.5,
        config=make_policy(),
    )

    assert result["calibrated_metrics"] is None

    assert not result["evaluation_policy_passed"]

    assert "CALIBRATION_UNAVAILABLE" in result["review_reasons"]


def test_insufficient_independent_test_examples():
    result = evaluate_test_partition(
        labels=np.array([0, 1]),
        raw_scores=np.array([0.10, 0.90]),
        calibration=make_calibration(),
        training_frequency=0.5,
        config=LandslideEvaluationConfig(),
    )

    assert not result["evaluation_policy_passed"]

    assert "INSUFFICIENT_TEST_EXAMPLES" in result["review_reasons"]


def test_document_checksum_verification():
    document = {
        "status": "DEVELOPMENT",
    }

    document["report_sha256"] = canonical_sha256(document)

    verify_document_checksum(
        document,
        "report_sha256",
    )


def test_modified_document_rejected():
    document = {
        "status": "DEVELOPMENT",
    }

    document["report_sha256"] = canonical_sha256(document)

    document["status"] = "MODIFIED"

    with pytest.raises(
        ValueError,
        match="Invalid document checksum",
    ):
        verify_document_checksum(
            document,
            "report_sha256",
        )


def test_real_selected_training_report(
    selected_training_run,
):
    (
        dataset,
        split_report,
        training_report,
        _,
    ) = selected_training_run

    verify_training_report(
        dataset=dataset,
        split_report=split_report,
        training_report=training_report,
    )


def test_modified_training_report_rejected(
    selected_training_run,
):
    (
        dataset,
        split_report,
        training_report,
        _,
    ) = selected_training_run

    modified = deepcopy(training_report)

    modified["selected_candidate_count"] += 1

    with pytest.raises(
        ValueError,
        match="Invalid document checksum",
    ):
        verify_training_report(
            dataset=dataset,
            split_report=split_report,
            training_report=modified,
        )


def test_explicit_artifact_trust_required(
    selected_training_run,
    tmp_path,
):
    (
        dataset,
        split_report,
        _,
        report_path,
    ) = selected_training_run

    with pytest.raises(
        ValueError,
        match="Explicit local model trust",
    ):
        run_landslide_independent_evaluation(
            dataset=dataset,
            split_report=split_report,
            training_report_path=report_path,
            config=make_policy(),
            output_path=(tmp_path / "evaluation.json"),
        )


def test_modified_model_artifact_rejected(
    selected_training_run,
    tmp_path,
):
    (
        dataset,
        split_report,
        training_report,
        report_path,
    ) = selected_training_run

    artifact_path = report_path.parent / training_report["artifacts"][0]["artifact_path"]

    with artifact_path.open("ab") as file:
        file.write(b"modified")

    with pytest.raises(
        ValueError,
        match="Model artifact checksum mismatch",
    ):
        run_landslide_independent_evaluation(
            dataset=dataset,
            split_report=split_report,
            training_report_path=report_path,
            config=make_policy(),
            output_path=(tmp_path / "evaluation.json"),
            trust_local_models=True,
        )


def test_real_independent_evaluation(
    selected_training_run,
    tmp_path,
):
    (
        dataset,
        split_report,
        training_report,
        report_path,
    ) = selected_training_run

    output_path = tmp_path / "evaluation.json"

    report = run_landslide_independent_evaluation(
        dataset=dataset,
        split_report=split_report,
        training_report_path=report_path,
        config=make_policy(),
        output_path=output_path,
        trust_local_models=True,
    )

    assert output_path.is_file()

    assert report["evaluated_candidate_count"] > 0

    assert report["calibrated_candidate_count"] > 0

    assert report["independent_test_evaluated"]

    assert not report["models_retrained"]

    assert not report["independent_test_used_for_calibration"]

    assert not report["model_selection_using_test_performed"]

    assert not report["production_approval"]

    assert report["parent_training_report_sha256"] == training_report["training_report_sha256"]

    for group in report["groups"]:
        assert group["validation_predictions_reproduced"]

        assert group["calibration"]["calibration_partition"] == ("VALIDATION")

        assert group["test_predictions"]

        verify_document_checksum(
            group,
            "group_evaluation_sha256",
        )

        verify_document_checksum(
            group["calibration"],
            "calibration_sha256",
        )

    verify_document_checksum(
        report,
        "evaluation_report_sha256",
    )

    saved_report = json.loads(output_path.read_text(encoding="utf-8"))

    assert saved_report == report


def test_no_selected_candidates(tmp_path):
    dataset = make_balanced_dataset(tmp_path)

    split_report = build_landslide_split_report(
        dataset=dataset,
        policy=LandslideSplitPolicy(),
    )

    training_report, report_path = run_landslide_training(
        dataset=dataset,
        split_report=split_report,
        config=LandslideMLConfig(candidate_models=("logistic_regression",)),
        output_root=tmp_path / "models",
        acknowledge_development_training=True,
        confirmed_dataset_sha256=(dataset["dataset_sha256"]),
    )

    assert training_report["selected_candidate_count"] == 0

    result = run_landslide_independent_evaluation(
        dataset=dataset,
        split_report=split_report,
        training_report_path=report_path,
        config=make_policy(),
        output_path=(tmp_path / "evaluation.json"),
    )

    assert result["status"] == ("NO_SELECTED_CANDIDATES")

    assert not result["independent_test_evaluated"]

    assert not result["production_approval"]
