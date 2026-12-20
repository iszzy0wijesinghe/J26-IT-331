"""C4 behavioral model training pipeline (Part 6).

Pipeline::

    load_dataset -> split_records (grouped) -> fit preprocessor on train
    -> train candidates -> evaluate on validation -> select champion
    -> evaluate champion on held-out test -> save artifacts

Candidate models (dependency-free baselines):

- ``anomaly_baseline``: robust z-score anomaly detector fit on TRUSTED
  training records only (unsupervised baseline).
- ``logistic_regression``: supervised binary classifier.

Random Forest / XGBoost / Isolation Forest require third-party
dependencies (scikit-learn/xgboost) that are NOT currently declared in
``pyproject.toml``; adding them needs Core approval. The candidate
interface is model-agnostic so approved libraries can be added later
without changing this pipeline.

IMPORTANT: this pipeline must only be run on audited, provenance-tracked
datasets. The bundled synthetic fixture is for functional validation
only; no real-world performance is claimed from it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from components.c4_trust.behavior_model import (
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
    AnomalyBaselineModel,
    BehaviorModel,
    LogisticRegressionModel,
)
from components.c4_trust.dataset_audit import (
    audit_records,
    require_valid_dataset,
)
from components.c4_trust.dataset_loader import (
    BehavioralRecord,
    DatasetSplit,
    load_dataset,
    split_records,
)
from components.c4_trust.decision_tree_model import DecisionTreeBehaviorModel
from components.c4_trust.evaluate import (
    InferenceBenchmark,
    benchmark_inference,
    classification_metrics,
)
from components.c4_trust.model_registry import save_champion
from components.c4_trust.preprocessing import FeaturePreprocessor
from components.c4_trust.threshold_selection import optimize_threshold

CANDIDATES = ("anomaly_baseline", "logistic_regression", "decision_tree")


@dataclass
class TrainedCandidate:
    name: str
    model: BehaviorModel
    model_data: dict[str, Any]
    validation_metrics: dict[str, Any]


@dataclass
class TrainingResult:
    split: DatasetSplit
    preprocessor: FeaturePreprocessor
    candidates: list[TrainedCandidate]
    champion: TrainedCandidate
    test_metrics: dict[str, Any]
    benchmark: InferenceBenchmark | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


def _to_vectors(
    records: list[BehavioralRecord], preprocessor: FeaturePreprocessor
) -> tuple[list[list[float]], list[str], list[float]]:
    vectors, labels, scores_placeholder = [], [], []
    for r in records:
        vectors.append(preprocessor.transform(r.features))
        labels.append(r.label)
    return vectors, labels, scores_placeholder


def _labels_binary(records: list[BehavioralRecord]) -> list[int]:
    return [1 if r.label == SUSPICIOUS_LABEL else 0 for r in records]


def _probs(model: BehaviorModel, vectors: list[list[float]]) -> list[float]:
    return [model.predict_proba_suspicious(v) for v in vectors]


def _labels_from_probs(
    probs: list[float], threshold: float
) -> list[str]:
    return [
        SUSPICIOUS_LABEL if p >= threshold else TRUSTED_LABEL for p in probs
    ]


def train_candidates(
    train_records: list[BehavioralRecord],
    preprocessor: FeaturePreprocessor,
    *,
    threshold: float = 0.5,
) -> list[TrainedCandidate]:
    """Train all candidate models on the training split."""
    vectors, labels, _ = _to_vectors(train_records, preprocessor)
    candidates: list[TrainedCandidate] = []

    # Unsupervised baseline: fit on TRUSTED records only.
    normal_vectors = [
        v for v, r in zip(vectors, train_records, strict=False) if r.label == TRUSTED_LABEL
    ]
    anomaly = AnomalyBaselineModel().fit(normal_vectors)
    candidates.append(
        TrainedCandidate(
            name="anomaly_baseline",
            model=anomaly,
            model_data=anomaly.to_dict(),
            validation_metrics={},
        )
    )

    # Supervised logistic regression.
    logreg = LogisticRegressionModel().fit(vectors, _labels_binary(train_records))
    candidates.append(
        TrainedCandidate(
            name="logistic_regression",
            model=logreg,
            model_data=logreg.to_dict(),
            validation_metrics={},
        )
    )
    tree = DecisionTreeBehaviorModel(
        max_depth=4,
        min_leaf=10,
    ).fit(vectors, _labels_binary(train_records))

    candidates.append(
        TrainedCandidate(
            name="decision_tree",
            model=tree,
            model_data=tree.to_dict(),
            validation_metrics={},
        )
    )

    return candidates


def evaluate_candidate(
    candidate: TrainedCandidate,
    records: list[BehavioralRecord],
    preprocessor: FeaturePreprocessor,
    *,
    threshold: float | None = 0.5,
) -> dict[str, Any]:
    vectors, y_true, _ = _to_vectors(records, preprocessor)
    probs = _probs(candidate.model, vectors)

    selection = None

    if threshold is None:
        selection = optimize_threshold(y_true, probs)
        threshold = selection["selected_threshold"]

    if (
        isinstance(threshold, bool)
        or not isinstance(threshold, (int, float))
        or not 0 <= threshold <= 1
    ):
        raise ValueError("Invalid classification threshold")

    y_pred = _labels_from_probs(probs, threshold)
    metrics = classification_metrics(y_true, y_pred, scores=probs)
    latency = benchmark_inference(
        lambda v: candidate.model.predict_proba_suspicious(v), vectors[:50]
    )
    return {
        "threshold": threshold,
        "metrics": metrics.to_dict(),
        "latency": latency.to_dict(),
        "threshold_search": selection,
    }


def select_champion(
    candidates: list[TrainedCandidate],
    validation_records: list[BehavioralRecord],
    preprocessor: FeaturePreprocessor,
    *,
    threshold: float | None = 0.5,
) -> TrainedCandidate:
    """Select champion using deterministic validation metrics."""
    best = None
    best_key = None
    for c in candidates:
        report = evaluate_candidate(
            c, validation_records, preprocessor, threshold=threshold
        )
        c.validation_metrics = report
        m = report["metrics"]
        key = (
            m["macro_f1"],
            m["pr_auc"] if m["pr_auc"] is not None else -1.0,
            m["suspicious_recall"],
            -m["fpr"],
        )
        if best_key is None or key > best_key:
            best_key = key
            best = c
    assert best is not None
    return best


def train_pipeline(
    records: list[BehavioralRecord],
    *,
    seed: int = 42,
    threshold: float | None = 0.5,
    model_version: str = "c4-behavioral/1.0",
    evaluate_test: bool = True,
) -> TrainingResult:
    """Full train/validate/test pipeline on grouped records."""
    dataset_audit = audit_records(records)
    require_valid_dataset(dataset_audit)

    split = split_records(records, seed=seed)
    preprocessor = FeaturePreprocessor().fit(
        [r.features for r in split.train]
    )

    candidates = train_candidates(split.train, preprocessor)
    # Select the model and its threshold using validation data only.
    champion = select_champion(
        candidates, split.validation, preprocessor, threshold=threshold
    )

    selected_threshold = champion.validation_metrics["threshold"]

    test_report = {}
    latency = None

    if evaluate_test:
        test_report = evaluate_candidate(
            champion,
            split.test,
            preprocessor,
            threshold=selected_threshold,
        )

        latency = benchmark_inference(
            lambda v: champion.model.predict_proba_suspicious(v),
            _to_vectors(split.test[:100], preprocessor)[0],
        )

    metadata = {
        "model_version": model_version,
        "kind": champion.name,
        "threshold": selected_threshold,
        "threshold_selection": (
            "validation_optimized" if threshold is None else "fixed"
        ),
        "seed": seed,
        "dataset_audit": dataset_audit,
        "dataset_sha256": dataset_audit["dataset_sha256"],
        "production_approved": False,
        "test_evaluated": evaluate_test,
        "split_sizes": {
            "train": len(split.train),
            "validation": len(split.validation),
            "test": len(split.test),
        },
        "feature_schema_version": preprocessor.to_dict()["feature_schema_version"],
        "candidate_selection": "validation macro_f1, PR-AUC, recall, then lower FPR",
    }
    return TrainingResult(
        split=split,
        preprocessor=preprocessor,
        candidates=candidates,
        champion=champion,
        test_metrics=test_report,
        benchmark=latency,
        metadata=metadata,
    )


def save_training_result(
    result: TrainingResult,
    directory: str | Path,
    *,
    evaluation_extra: dict[str, Any] | None = None,
) -> Path:
    """Persist champion artifacts + evaluation results."""
    champion = result.champion
    eval_payload = {
        "validation": champion.validation_metrics,
        "test": result.test_metrics,
        "benchmark": result.benchmark.to_dict() if result.benchmark else None,
        "candidates": {
            c.name: c.validation_metrics for c in result.candidates
        },
        "metadata": result.metadata,
    }
    if evaluation_extra:
        eval_payload.update(evaluation_extra)
    return save_champion(
        directory,
        model=champion.model,
        model_data=champion.model_data,
        preprocessor=result.preprocessor,
        metadata=result.metadata,
        evaluation_results=eval_payload,
    )


def run_training(
    dataset_path: str | Path,
    output_dir: str | Path,
    *,
    seed: int = 42,
    threshold: float = 0.5,
) -> TrainingResult:
    """Convenience: load dataset, train, save artifacts, return result."""
    records = load_dataset(dataset_path)
    result = train_pipeline(records, seed=seed, threshold=threshold)
    save_training_result(result, output_dir)
    return result
