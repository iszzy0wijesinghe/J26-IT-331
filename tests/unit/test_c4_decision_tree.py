"""Tests for the C4 shallow decision-tree candidate."""

import json

import pytest

from components.c4_trust.behavior_model import load_model
from components.c4_trust.dataset_loader import generate_synthetic_records
from components.c4_trust.decision_tree_model import DecisionTreeBehaviorModel
from components.c4_trust.train import train_pipeline


def fitted_tree():
    vectors = [[x] for x in (
        -4.0, -3.0, -2.0,
        -0.2, 0.0, 0.2,
        2.0, 3.0, 4.0,
    )]

    labels = [1, 1, 1, 0, 0, 0, 1, 1, 1]

    return DecisionTreeBehaviorModel(
        max_depth=3,
        min_leaf=2,
    ).fit(vectors, labels)


def test_tree_learns_nonlinear_behavior():
    model = fitted_tree()

    assert model.predict([-3.0]) == "SUSPICIOUS"
    assert model.predict([0.0]) == "TRUSTED"
    assert model.predict([3.0]) == "SUSPICIOUS"


def test_tree_artifact_roundtrip():
    model = fitted_tree()

    loaded = load_model(
        json.loads(json.dumps(model.to_dict()))
    )

    for x in (-3.0, 0.0, 3.0):
        assert (
            loaded.predict_proba_suspicious([x])
            == model.predict_proba_suspicious([x])
        )


def test_tree_rejects_invalid_artifact():
    data = fitted_tree().to_dict()

    data["tree"]["feature"] = 999

    with pytest.raises(ValueError, match="Invalid tree split"):
        load_model(data)


def test_tree_rejects_invalid_inference():
    model = fitted_tree()

    with pytest.raises(ValueError, match="Invalid inference"):
        model.predict_proba_suspicious([float("nan")])


def test_validation_only_candidate_comparison():
    records = generate_synthetic_records(
        seed=42,
        n_devices=24,
        packets_per_device=12,
    )

    result = train_pipeline(
        records,
        seed=42,
        threshold=None,
        evaluate_test=False,
    )

    assert {candidate.name for candidate in result.candidates} == {
        "anomaly_baseline",
        "logistic_regression",
        "decision_tree",
    }

    assert result.test_metrics == {}
    assert result.benchmark is None
    assert not result.metadata["test_evaluated"]
    assert not result.metadata["production_approved"]
