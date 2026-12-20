"""Validation-only threshold selection regression tests."""

import pytest

from components.c4_trust.dataset_loader import (
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
    generate_synthetic_records,
)
from components.c4_trust.evaluate import average_precision
from components.c4_trust.threshold_selection import optimize_threshold
from components.c4_trust.train import train_pipeline


def test_threshold_finds_separable_boundary():
    labels = [
        TRUSTED_LABEL,
        TRUSTED_LABEL,
        SUSPICIOUS_LABEL,
        SUSPICIOUS_LABEL,
    ]

    result = optimize_threshold(labels, [0.1, 0.2, 0.25, 0.4])

    assert result["selected_threshold"] == 0.25
    assert result["selected_metrics"]["macro_f1"] == 1.0
    assert result["selected_metrics"]["fpr"] == 0.0
    assert result["selected_metrics"]["fnr"] == 0.0


def test_threshold_processes_equal_scores_together():
    result = optimize_threshold(
        [TRUSTED_LABEL, SUSPICIOUS_LABEL],
        [0.4, 0.4],
    )

    selected = result["selected_metrics"]

    assert selected["threshold"] == 0.4
    assert selected["suspicious_recall"] == 1.0
    assert selected["fpr"] == 1.0


@pytest.mark.parametrize(
    ("labels", "scores"),
    [
        ([TRUSTED_LABEL, TRUSTED_LABEL], [0.1, 0.2]),
        ([TRUSTED_LABEL, SUSPICIOUS_LABEL], [float("nan"), 0.5]),
        ([TRUSTED_LABEL, SUSPICIOUS_LABEL], [0.1]),
        ([TRUSTED_LABEL, SUSPICIOUS_LABEL], [0.1, 1.5]),
    ],
)
def test_threshold_rejects_invalid_inputs(labels, scores):
    with pytest.raises(ValueError):
        optimize_threshold(labels, scores)


def test_average_precision_is_independent_of_tied_score_order():
    first = average_precision(
        [TRUSTED_LABEL, SUSPICIOUS_LABEL],
        [0.5, 0.5],
        SUSPICIOUS_LABEL,
    )

    second = average_precision(
        [SUSPICIOUS_LABEL, TRUSTED_LABEL],
        [0.5, 0.5],
        SUSPICIOUS_LABEL,
    )

    assert first == second == 0.5


def test_training_uses_validation_selected_threshold_for_test():
    records = generate_synthetic_records(
        seed=42,
        n_devices=24,
        packets_per_device=12,
    )

    result = train_pipeline(records, seed=42, threshold=None)

    chosen = result.metadata["threshold"]

    assert result.metadata["threshold_selection"] == "validation_optimized"
    assert result.test_metrics["threshold"] == chosen
    assert result.champion.validation_metrics["threshold"] == chosen

    labels = [record.label for record in result.split.validation]

    scores = [
        result.champion.model.predict_proba_suspicious(
            result.preprocessor.transform(record.features)
        )
        for record in result.split.validation
    ]

    assert optimize_threshold(labels, scores)["selected_threshold"] == chosen
    assert not result.metadata["production_approved"]
