"""Dependency-free shallow decision tree for C4 research."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any

from components.c4_trust.behavior_model import (
    MODEL_FORMAT_VERSION,
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
)


def finite_number(value):
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def gini(positives, total):
    p = positives / total
    return 2 * p * (1 - p)


@dataclass
class DecisionTreeBehaviorModel:
    max_depth: int = 4
    min_leaf: int = 10
    model_version: str = "c4-decision-tree/1.0"
    n_features: int = 0
    tree: dict[str, Any] = field(default_factory=dict)
    fitted: bool = False

    def __post_init__(self):
        if type(self.max_depth) is not int or not 1 <= self.max_depth <= 8:
            raise ValueError("Invalid maximum tree depth")

        if type(self.min_leaf) is not int or self.min_leaf < 2:
            raise ValueError("Invalid minimum leaf size")

    def fit(self, vectors, labels):
        if not vectors or len(vectors) != len(labels):
            raise ValueError("Invalid training data")

        if set(labels) != {0, 1}:
            raise ValueError("Training requires both classes")

        self.n_features = len(vectors[0])

        if not self.n_features:
            raise ValueError("No training features")

        for vector in vectors:
            if len(vector) != self.n_features:
                raise ValueError("Inconsistent vector length")

            if not all(finite_number(value) for value in vector):
                raise ValueError("Nonfinite training feature")

        def build(indices, depth):
            total = len(indices)
            positives = sum(labels[i] for i in indices)

            leaf = {"score": positives / total}

            if (
                depth >= self.max_depth
                or total < 2 * self.min_leaf
                or positives in (0, total)
            ):
                return leaf

            best_gain = 0.0
            best_feature = None
            best_threshold = None

            parent_loss = total * gini(positives, total)

            for feature in range(self.n_features):
                ordered = sorted(
                    indices,
                    key=lambda index: vectors[index][feature],
                )

                left_positive = 0

                for cut in range(1, total):
                    previous = ordered[cut - 1]
                    current = ordered[cut]

                    left_positive += labels[previous]

                    if (
                        cut < self.min_leaf
                        or total - cut < self.min_leaf
                    ):
                        continue

                    low = vectors[previous][feature]
                    high = vectors[current][feature]

                    if low == high:
                        continue

                    right_positive = positives - left_positive

                    loss = (
                        cut * gini(left_positive, cut)
                        + (total - cut)
                        * gini(right_positive, total - cut)
                    )

                    gain = parent_loss - loss

                    if gain > best_gain + 1e-12:
                        threshold = low / 2 + high / 2

                        if threshold >= high:
                            threshold = low

                        best_gain = gain
                        best_feature = feature
                        best_threshold = threshold

            if best_feature is None:
                return leaf

            left = [
                index for index in indices
                if vectors[index][best_feature] <= best_threshold
            ]

            right = [
                index for index in indices
                if vectors[index][best_feature] > best_threshold
            ]

            if min(len(left), len(right)) < self.min_leaf:
                return leaf

            return {
                "feature": best_feature,
                "threshold": best_threshold,
                "left": build(left, depth + 1),
                "right": build(right, depth + 1),
            }

        self.tree = build(list(range(len(vectors))), 0)
        self.fitted = True
        return self

    def predict_proba_suspicious(self, vector):
        if (
            not self.fitted
            or len(vector) != self.n_features
            or not all(finite_number(value) for value in vector)
        ):
            raise ValueError("Invalid inference vector")

        node = self.tree

        while "score" not in node:
            if vector[node["feature"]] <= node["threshold"]:
                node = node["left"]
            else:
                node = node["right"]

        return float(node["score"])

    def predict(self, vector, *, threshold=0.5):
        score = self.predict_proba_suspicious(vector)

        if score >= threshold:
            return SUSPICIOUS_LABEL

        return TRUSTED_LABEL

    def to_dict(self):
        return {
            "format": MODEL_FORMAT_VERSION,
            "kind": "decision_tree",
            "model_version": self.model_version,
            "max_depth": self.max_depth,
            "min_leaf": self.min_leaf,
            "n_features": self.n_features,
            "tree": self.tree,
            "fitted": self.fitted,
        }

    @classmethod
    def from_dict(cls, data):
        if (
            data.get("format") != MODEL_FORMAT_VERSION
            or data.get("kind") != "decision_tree"
            or data.get("fitted") is not True
        ):
            raise ValueError("Invalid decision tree artifact")

        model = cls(
            max_depth=data["max_depth"],
            min_leaf=data["min_leaf"],
            model_version=data["model_version"],
        )

        model.n_features = data["n_features"]

        if type(model.n_features) is not int or model.n_features <= 0:
            raise ValueError("Invalid tree feature count")

        def validate(node, depth):
            if not isinstance(node, dict) or depth > model.max_depth:
                raise ValueError("Invalid tree node")

            if set(node) == {"score"}:
                score = node["score"]

                if not finite_number(score) or not 0 <= score <= 1:
                    raise ValueError("Invalid leaf score")

                return

            if (
                set(node) != {"feature", "threshold", "left", "right"}
                or depth >= model.max_depth
            ):
                raise ValueError("Invalid branch node")

            feature = node["feature"]

            if (
                type(feature) is not int
                or not 0 <= feature < model.n_features
                or not finite_number(node["threshold"])
            ):
                raise ValueError("Invalid tree split")

            validate(node["left"], depth + 1)
            validate(node["right"], depth + 1)

        validate(data["tree"], 0)

        model.tree = data["tree"]
        model.fitted = True
        return model
