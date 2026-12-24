"""Tests for development landslide classification training."""

from copy import deepcopy

import numpy as np
import pytest
from pydantic import ValidationError
from test_c3_landslide_dataset_splitter import (
    make_balanced_dataset,
)

from components.c3_forecasting.landslide_dataset_splitter import (
    LandslideSplitPolicy,
    build_landslide_split_report,
)
from components.c3_forecasting.landslide_ml_training import (
    LandslideMLConfig,
    build_feature_matrix,
    build_label_vector,
    calculate_brier_improvement,
    candidate_rank,
    determine_candidate_eligibility,
    evaluate_classifier_scores,
    load_landslide_ml_config,
    make_estimator,
    predict_positive_scores,
    run_landslide_training,
    train_classification_group,
    verify_training_documents,
)
from components.c3_forecasting.operational_ml_training import (
    canonical_sha256,
)

FEATURE_NAMES = [
    "rainfall",
    "soil_moisture",
]


def make_example(
    example_id,
    rainfall,
    moisture,
    label,
):
    return {
        "example_id": example_id,
        "features": {
            "rainfall": rainfall,
            "soil_moisture": moisture,
        },
        "candidate_label": label,
    }


def make_training_rows():
    rows = []

    for index in range(20):
        rows.append(
            make_example(
                f"negative-{index}",
                1.0 + index * 0.1,
                0.20,
                0,
            )
        )

        rows.append(
            make_example(
                f"positive-{index}",
                40.0 + index * 0.1,
                0.85,
                1,
            )
        )

    return rows


def make_validation_rows():
    return [
        make_example(
            "validation-1",
            2.0,
            0.22,
            0,
        ),
        make_example(
            "validation-2",
            42.0,
            0.83,
            1,
        ),
        make_example(
            "validation-3",
            1.5,
            0.19,
            0,
        ),
        make_example(
            "validation-4",
            41.0,
            0.87,
            1,
        ),
    ]


def make_ml_config():
    return LandslideMLConfig(candidate_models=("logistic_regression",))


def make_split_policy():
    return LandslideSplitPolicy(
        training_fraction=1 / 3,
        validation_fraction=1 / 3,
        test_fraction=1 / 3,
        embargo_seconds=0,
        minimum_training_examples=2,
        minimum_validation_examples=2,
        minimum_test_examples=2,
        minimum_training_positive_incidents=1,
        minimum_validation_positive_incidents=1,
        minimum_test_positive_incidents=1,
        minimum_non_event_evidence_records_per_partition=1,
    )


@pytest.fixture
def classification_documents(tmp_path):
    dataset = make_balanced_dataset(tmp_path)

    split_report = build_landslide_split_report(
        dataset=dataset,
        policy=make_split_policy(),
    )

    return dataset, split_report


def test_default_configuration():
    config = load_landslide_ml_config()

    assert config.ml_version == ("landslide-ml-1.0.0")

    assert len(config.candidate_models) == 3


def test_duplicate_candidate_models():
    with pytest.raises(ValidationError):
        LandslideMLConfig(
            candidate_models=(
                "logistic_regression",
                "logistic_regression",
            )
        )


def test_empty_candidate_models():
    with pytest.raises(ValidationError):
        LandslideMLConfig(candidate_models=())


def test_invalid_candidate_model():
    with pytest.raises(ValidationError):
        LandslideMLConfig(candidate_models=("unsupported_algorithm",))


def test_feature_matrix_order():
    rows = [
        make_example(
            "example-1",
            12.0,
            0.40,
            0,
        )
    ]

    matrix = build_feature_matrix(
        rows,
        [
            "soil_moisture",
            "rainfall",
        ],
    )

    assert matrix.shape == (1, 2)

    assert matrix[0].tolist() == [
        0.40,
        12.0,
    ]


def test_missing_values_preserved():
    rows = [
        make_example(
            "example-1",
            None,
            0.40,
            0,
        )
    ]

    matrix = build_feature_matrix(
        rows,
        FEATURE_NAMES,
    )

    assert np.isnan(matrix[0, 0])


def test_zero_preserved():
    rows = [
        make_example(
            "example-1",
            0.0,
            0.40,
            0,
        )
    ]

    matrix = build_feature_matrix(
        rows,
        FEATURE_NAMES,
    )

    assert matrix[0, 0] == 0.0


@pytest.mark.parametrize(
    "value",
    [
        True,
        "12.0",
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_invalid_numeric_feature(value):
    rows = [
        make_example(
            "example-1",
            value,
            0.40,
            0,
        )
    ]

    with pytest.raises(ValueError):
        build_feature_matrix(
            rows,
            FEATURE_NAMES,
        )


def test_missing_feature_rejected():
    rows = [
        make_example(
            "example-1",
            12.0,
            0.40,
            0,
        )
    ]

    with pytest.raises(
        ValueError,
        match="Missing expected feature",
    ):
        build_feature_matrix(
            rows,
            [
                "rainfall",
                "unknown_feature",
            ],
        )


def test_binary_labels():
    labels = build_label_vector(
        [
            make_example(
                "a",
                1.0,
                0.20,
                0,
            ),
            make_example(
                "b",
                40.0,
                0.80,
                1,
            ),
        ]
    )

    assert labels.tolist() == [
        0,
        1,
    ]


@pytest.mark.parametrize(
    "label",
    [
        None,
        True,
        -1,
        2,
        "1",
    ],
)
def test_invalid_candidate_label(label):
    with pytest.raises(ValueError):
        build_label_vector(
            [
                make_example(
                    "example-1",
                    1.0,
                    0.20,
                    label,
                )
            ]
        )


def test_perfect_classification_metrics():
    metrics = evaluate_classifier_scores(
        np.array([0, 1, 0, 1]),
        np.array([0.0, 1.0, 0.0, 1.0]),
    )

    assert metrics["brier_score"] == 0.0

    assert metrics["average_precision"] == 1.0

    assert metrics["roc_auc"] == 1.0


def test_frequency_baseline_metrics():
    metrics = evaluate_classifier_scores(
        np.array([0, 1, 0, 1]),
        np.array([0.5, 0.5, 0.5, 0.5]),
    )

    assert metrics["brier_score"] == pytest.approx(0.25)

    assert metrics["average_precision"] == pytest.approx(0.50)

    assert metrics["roc_auc"] == pytest.approx(0.50)


def test_single_class_evaluation_rejected():
    with pytest.raises(
        ValueError,
        match="both classes",
    ):
        evaluate_classifier_scores(
            np.array([0, 0]),
            np.array([0.2, 0.3]),
        )


def test_brier_improvement():
    improvement = calculate_brier_improvement(
        0.25,
        0.10,
    )

    assert improvement == pytest.approx(60.0)


def test_worse_than_baseline():
    improvement = calculate_brier_improvement(
        0.20,
        0.30,
    )

    assert improvement == pytest.approx(-50.0)


def test_zero_baseline():
    assert (
        calculate_brier_improvement(
            0.0,
            0.0,
        )
        is None
    )


def test_candidate_selection_policy():
    result = determine_candidate_eligibility(
        candidate_metrics={
            "brier_score": 0.10,
            "average_precision": 0.90,
        },
        baseline_metrics={
            "brier_score": 0.25,
            "average_precision": 0.50,
        },
        config=make_ml_config(),
    )

    assert result["eligible_for_selection"]

    assert result["brier_improvement_percent"] == pytest.approx(60.0)


def test_no_improvement_rejected():
    result = determine_candidate_eligibility(
        candidate_metrics={
            "brier_score": 0.25,
            "average_precision": 0.50,
        },
        baseline_metrics={
            "brier_score": 0.25,
            "average_precision": 0.50,
        },
        config=make_ml_config(),
    )

    assert not result["eligible_for_selection"]


def test_average_precision_degradation():
    result = determine_candidate_eligibility(
        candidate_metrics={
            "brier_score": 0.10,
            "average_precision": 0.40,
        },
        baseline_metrics={
            "brier_score": 0.25,
            "average_precision": 0.50,
        },
        config=make_ml_config(),
    )

    assert not result["eligible_for_selection"]

    assert "INSUFFICIENT_AVERAGE_PRECISION_LIFT" in result["rejection_reasons"]


def test_candidate_ranking():
    first = {
        "model": "logistic_regression",
        "validation_metrics": {
            "brier_score": 0.15,
            "average_precision": 0.80,
            "log_loss": 0.40,
        },
    }

    second = {
        "model": "random_forest",
        "validation_metrics": {
            "brier_score": 0.10,
            "average_precision": 0.90,
            "log_loss": 0.30,
        },
    }

    assert candidate_rank(second) < candidate_rank(first)


@pytest.mark.parametrize(
    "model_name",
    [
        "logistic_regression",
        "random_forest",
        "hist_gradient_boosting",
    ],
)
def test_real_classifier_training(model_name):
    training_rows = make_training_rows()

    estimator = make_estimator(
        model_name,
        LandslideMLConfig(
            random_forest_estimators=10,
            gradient_boosting_iterations=10,
            gradient_boosting_min_samples_leaf=2,
        ),
    )

    estimator.fit(
        build_feature_matrix(
            training_rows,
            FEATURE_NAMES,
        ),
        build_label_vector(training_rows),
    )

    scores = predict_positive_scores(
        estimator,
        build_feature_matrix(
            make_validation_rows(),
            FEATURE_NAMES,
        ),
    )

    assert len(scores) == 4

    assert np.all(np.isfinite(scores))

    assert np.all(scores >= 0.0)

    assert np.all(scores <= 1.0)


def test_select_real_ml_candidate():
    report, estimator = train_classification_group(
        training_rows=make_training_rows(),
        validation_rows=make_validation_rows(),
        feature_names=FEATURE_NAMES,
        config=make_ml_config(),
    )

    assert estimator is not None

    assert report["status"] == ("DEVELOPMENT_CANDIDATE_SELECTED")

    assert report["selected_candidate"]["model"] == "logistic_regression"

    assert len(report["selected_validation_predictions"]) == 4


def test_training_frequency_only():
    training_rows = make_training_rows()

    training_rows.extend(
        [
            make_example(
                f"additional-negative-{index}",
                1.0,
                0.20,
                0,
            )
            for index in range(40)
        ]
    )

    report, _ = train_classification_group(
        training_rows=training_rows,
        validation_rows=make_validation_rows(),
        feature_names=FEATURE_NAMES,
        config=make_ml_config(),
    )

    assert report["baseline"]["training_event_frequency"] == pytest.approx(0.25)


def test_training_validation_overlap():
    rows = make_training_rows()

    with pytest.raises(
        ValueError,
        match="overlap",
    ):
        train_classification_group(
            training_rows=rows,
            validation_rows=rows,
            feature_names=FEATURE_NAMES,
            config=make_ml_config(),
        )


def test_all_training_features_missing():
    training = [
        make_example(
            "training-1",
            None,
            None,
            0,
        ),
        make_example(
            "training-2",
            None,
            None,
            1,
        ),
    ]

    report, estimator = train_classification_group(
        training_rows=training,
        validation_rows=make_validation_rows(),
        feature_names=FEATURE_NAMES,
        config=make_ml_config(),
    )

    assert estimator is None

    assert report["status"] == ("NO_AVAILABLE_TRAINING_FEATURES")


def test_constant_features_do_not_force_selection():
    training = [
        make_example(
            f"constant-training-{index}",
            5.0,
            0.40,
            index % 2,
        )
        for index in range(20)
    ]

    validation = [
        make_example(
            f"constant-validation-{index}",
            5.0,
            0.40,
            index % 2,
        )
        for index in range(10)
    ]

    report, estimator = train_classification_group(
        training_rows=training,
        validation_rows=validation,
        feature_names=FEATURE_NAMES,
        config=make_ml_config(),
    )

    assert estimator is None

    assert report["status"] == ("NO_VALIDATION_ELIGIBLE_CANDIDATE")


def test_training_inputs_not_modified():
    training = make_training_rows()

    validation = make_validation_rows()

    original_training = deepcopy(training)

    original_validation = deepcopy(validation)

    train_classification_group(
        training_rows=training,
        validation_rows=validation,
        feature_names=FEATURE_NAMES,
        config=make_ml_config(),
    )

    assert training == original_training

    assert validation == original_validation


def test_deterministic_classification_training():
    arguments = {
        "training_rows": make_training_rows(),
        "validation_rows": make_validation_rows(),
        "feature_names": FEATURE_NAMES,
        "config": make_ml_config(),
    }

    first, _ = train_classification_group(**arguments)

    second, _ = train_classification_group(**arguments)

    assert first == second


def test_no_probability_calibration_claim():
    report, _ = train_classification_group(
        training_rows=make_training_rows(),
        validation_rows=make_validation_rows(),
        feature_names=FEATURE_NAMES,
        config=make_ml_config(),
    )

    assert not report["probability_calibration_completed"]

    assert not report["production_approval"]


def test_verified_split_documents(
    classification_documents,
):
    dataset, split_report = classification_documents

    verify_training_documents(
        dataset=dataset,
        split_report=split_report,
    )


def test_modified_split_rejected(
    classification_documents,
):
    dataset, split_report = classification_documents

    modified = deepcopy(split_report)

    modified["eligible_candidate_group_count"] += 1

    with pytest.raises(
        ValueError,
        match="verification failed",
    ):
        verify_training_documents(
            dataset=dataset,
            split_report=modified,
        )


def test_training_acknowledgement_required(
    classification_documents,
    tmp_path,
):
    dataset, split_report = classification_documents

    with pytest.raises(
        ValueError,
        match="acknowledgement",
    ):
        run_landslide_training(
            dataset=dataset,
            split_report=split_report,
            config=make_ml_config(),
            output_root=tmp_path / "models",
        )


def test_exact_dataset_confirmation_required(
    classification_documents,
    tmp_path,
):
    dataset, split_report = classification_documents

    assert split_report["eligible_candidate_group_count"] > 0

    with pytest.raises(
        ValueError,
        match="checksum confirmation",
    ):
        run_landslide_training(
            dataset=dataset,
            split_report=split_report,
            config=make_ml_config(),
            output_root=tmp_path / "models",
            acknowledge_development_training=True,
        )


def test_complete_training_report(
    classification_documents,
    tmp_path,
):
    dataset, split_report = classification_documents

    report, report_path = run_landslide_training(
        dataset=dataset,
        split_report=split_report,
        config=make_ml_config(),
        output_root=tmp_path / "models",
        acknowledge_development_training=True,
        confirmed_dataset_sha256=(dataset["dataset_sha256"]),
    )

    assert report_path.is_file()

    assert report["dataset_sha256"] == (dataset["dataset_sha256"])

    assert report["split_report_sha256"] == (split_report["split_report_sha256"])

    assert not report["independent_test_used_for_training"]

    assert not report["independent_test_used_for_selection"]

    assert not report["independent_test_evaluated"]

    assert not report["automatic_warning_authorized"]

    assert not report["production_approval"]

    document = deepcopy(report)

    expected_checksum = document.pop("training_report_sha256")

    assert canonical_sha256(document) == expected_checksum
