"""Behavioral trust models for GeoNex C4 Layer 2 (Part 6).

Pure-Python implementations so the pipeline runs without third-party ML
dependencies (scikit-learn/xgboost are NOT installed and adding them
requires Core dependency approval). These are development baselines, not
production model candidates.

Models:

- ``AnomalyBaselineModel`` — unsupervised robust-z-score anomaly scorer
  fit on TRUSTED/normal records only. Score = mean of per-feature
  |robust z| clipped to [0,1] via a logistic squash. Useful when labels
  are scarce (Isolation-Forest-style baseline, dependency-free).
- ``LogisticRegressionModel`` — supervised binary classifier
  (normal=0, suspicious=1) trained with full-batch gradient descent and
  L2 regularization. Interpretable baseline comparable to sklearn's
  LogisticRegression on small feature vectors.

Both models serialize to JSON via ``to_dict``/``from_dict`` and expose
``predict_proba_suspicious(vector) -> float`` and
``predict(vector, threshold) -> label``.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Protocol

MODEL_FORMAT_VERSION = "c4model/1.0"

SUSPICIOUS_LABEL = "SUSPICIOUS"
TRUSTED_LABEL = "TRUSTED"


class BehaviorModel(Protocol):
    """Inference interface shared by all behavioral models."""

    model_version: str

    def predict_proba_suspicious(self, vector: list[float]) -> float: ...

    def predict(self, vector: list[float], *, threshold: float = 0.5) -> str: ...


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    e = math.exp(x)
    return e / (1.0 + e)


# ---------------------------------------------------------------------------
# Unsupervised anomaly baseline (normal-only fitting)
# ---------------------------------------------------------------------------


@dataclass
class AnomalyBaselineModel:
    """Robust z-score anomaly detector fit on normal behavior only."""

    centers: list[float] = field(default_factory=list)
    scales: list[float] = field(default_factory=list)
    scale_factor: float = 1.4826
    sensitivity: float = 3.0
    model_version: str = "c4-anomaly-baseline/1.0"
    fitted: bool = False

    def fit(self, vectors: list[list[float]]) -> AnomalyBaselineModel:
        if not vectors:
            raise ValueError("cannot fit on empty data")
        n = len(vectors[0])
        if any(len(v) != n for v in vectors):
            raise ValueError("inconsistent vector sizes")
        self.centers = []
        self.scales = []
        for j in range(n):
            column = sorted(v[j] for v in vectors)
            median = _median(column)
            mad = _median([abs(x - median) for x in column])
            self.centers.append(median)
            # MAD=0 fallback: use std, then 1.0.
            scale = self.scale_factor * mad
            if scale <= 0:
                mean = sum(column) / len(column)
                var = sum((x - mean) ** 2 for x in column) / len(column)
                scale = math.sqrt(var) or 1.0
            self.scales.append(scale)
        self.fitted = True
        return self

    def outlier_score(self, vector: list[float]) -> float:
        """Mean robust |z| across features, unbounded >= 0."""
        if not self.fitted or len(vector) != len(self.centers):
            raise ValueError("model not fitted or vector size mismatch")
        total = 0.0
        for x, c, s in zip(vector, self.centers, self.scales, strict=False):
            total += abs(x - c) / s
        return total / len(vector)

    def predict_proba_suspicious(self, vector: list[float]) -> float:
        score = self.outlier_score(vector)
        # Squash: score ~ sensitivity -> p ~ 0.5.
        return _sigmoid((score - self.sensitivity) * 2.0)

    def predict(self, vector: list[float], *, threshold: float = 0.5) -> str:
        prob = self.predict_proba_suspicious(vector)
        return SUSPICIOUS_LABEL if prob >= threshold else TRUSTED_LABEL

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": MODEL_FORMAT_VERSION,
            "kind": "anomaly_baseline",
            "model_version": self.model_version,
            "centers": self.centers,
            "scales": self.scales,
            "scale_factor": self.scale_factor,
            "sensitivity": self.sensitivity,
            "fitted": self.fitted,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AnomalyBaselineModel:
        _check_format(data, "anomaly_baseline")
        return cls(
            centers=list(data["centers"]),
            scales=list(data["scales"]),
            scale_factor=float(data["scale_factor"]),
            sensitivity=float(data["sensitivity"]),
            model_version=data["model_version"],
            fitted=bool(data["fitted"]),
        )


# ---------------------------------------------------------------------------
# Supervised logistic regression (pure Python)
# ---------------------------------------------------------------------------


@dataclass
class LogisticRegressionModel:
    """Binary logistic regression trained by full-batch gradient descent."""

    weights: list[float] = field(default_factory=list)
    bias: float = 0.0
    learning_rate: float = 0.1
    l2: float = 0.001
    epochs: int = 500
    model_version: str = "c4-logreg/1.0"
    fitted: bool = False

    def fit(
        self,
        vectors: list[list[float]],
        labels: list[int],
        *,
        learning_rate: float | None = None,
        l2: float | None = None,
        epochs: int | None = None,
    ) -> LogisticRegressionModel:
        if not vectors or len(vectors) != len(labels):
            raise ValueError("vectors and labels must be non-empty and equal")
        n = len(vectors[0])
        if any(len(v) != n for v in vectors):
            raise ValueError("inconsistent vector sizes")
        if any(y not in (0, 1) for y in labels):
            raise ValueError("labels must be 0 or 1")
        if len(set(labels)) < 2:
            raise ValueError("need both classes to train")

        lr = learning_rate if learning_rate is not None else self.learning_rate
        reg = l2 if l2 is not None else self.l2
        n_epochs = epochs if epochs is not None else self.epochs

        w = [0.0] * n
        b = 0.0
        m = len(vectors)
        for _ in range(n_epochs):
            gw = [0.0] * n
            gb = 0.0
            for x, y in zip(vectors, labels, strict=False):
                z = b + sum(wi * xi for wi, xi in zip(w, x, strict=False))
                p = _sigmoid(z)
                err = p - y
                for j in range(n):
                    gw[j] += err * x[j]
                gb += err
            for j in range(n):
                w[j] -= lr * (gw[j] / m + reg * w[j])
            b -= lr * gb / m

        self.weights = w
        self.bias = b
        self.fitted = True
        return self

    def decision_score(self, vector: list[float]) -> float:
        if not self.fitted or len(vector) != len(self.weights):
            raise ValueError("model not fitted or vector size mismatch")
        return self.bias + sum(w * x for w, x in zip(self.weights, vector, strict=False))

    def predict_proba_suspicious(self, vector: list[float]) -> float:
        return _sigmoid(self.decision_score(vector))

    def predict(self, vector: list[float], *, threshold: float = 0.5) -> str:
        prob = self.predict_proba_suspicious(vector)
        return SUSPICIOUS_LABEL if prob >= threshold else TRUSTED_LABEL

    def to_dict(self) -> dict[str, Any]:
        return {
            "format": MODEL_FORMAT_VERSION,
            "kind": "logistic_regression",
            "model_version": self.model_version,
            "weights": self.weights,
            "bias": self.bias,
            "learning_rate": self.learning_rate,
            "l2": self.l2,
            "epochs": self.epochs,
            "fitted": self.fitted,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> LogisticRegressionModel:
        _check_format(data, "logistic_regression")
        return cls(
            weights=list(data["weights"]),
            bias=float(data["bias"]),
            learning_rate=float(data["learning_rate"]),
            l2=float(data["l2"]),
            epochs=int(data["epochs"]),
            model_version=data["model_version"],
            fitted=bool(data["fitted"]),
        )


def load_model(data: dict[str, Any]) -> BehaviorModel:
    """Deserialize a model artifact dict by kind."""
    kind = data.get("kind")
    if kind == "anomaly_baseline":
        return AnomalyBaselineModel.from_dict(data)
    if kind == "logistic_regression":
        return LogisticRegressionModel.from_dict(data)
    if kind == "decision_tree":
        from components.c4_trust.decision_tree_model import DecisionTreeBehaviorModel

        return DecisionTreeBehaviorModel.from_dict(data)

    raise ValueError(f"unknown model kind: {kind!r}")


def _check_format(data: dict[str, Any], kind: str) -> None:
    if data.get("format") != MODEL_FORMAT_VERSION:
        raise ValueError("unsupported model format version")
    if data.get("kind") != kind:
        raise ValueError(f"expected kind {kind!r}")


def _median(values: list[float]) -> float:
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2:
        return s[mid]
    return (s[mid - 1] + s[mid]) / 2.0
