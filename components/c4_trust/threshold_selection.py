"""Validation-only decision threshold optimization for C4."""

import math
from itertools import groupby

from components.c4_trust.dataset_loader import (
    SUSPICIOUS_LABEL,
    TRUSTED_LABEL,
    VALID_LABELS,
)


def optimize_threshold(labels, scores):
    if not labels or len(labels) != len(scores):
        raise ValueError("Labels and scores must have equal nonzero length")

    if set(labels) != VALID_LABELS:
        raise ValueError("Validation requires both behavioral classes")

    for score in scores:
        if (
            isinstance(score, bool)
            or not isinstance(score, (int, float))
            or not math.isfinite(score)
            or not 0 <= score <= 1
        ):
            raise ValueError("Invalid suspicious behavior score")

    positives = labels.count(SUSPICIOUS_LABEL)
    negatives = labels.count(TRUSTED_LABEL)

    tp = 0
    fp = 0
    curve = []

    def add_point(threshold):
        fn = positives - tp
        tn = negatives - fp

        suspicious_f1 = 2 * tp / (2 * tp + fp + fn)
        trusted_f1 = 2 * tn / (2 * tn + fp + fn)

        curve.append({
            "threshold": float(threshold),
            "macro_f1": (suspicious_f1 + trusted_f1) / 2,
            "suspicious_recall": tp / positives,
            "precision": tp / (tp + fp) if tp + fp else 0.0,
            "fpr": fp / negatives,
            "fnr": fn / positives,
            "tp": tp,
            "tn": tn,
            "fp": fp,
            "fn": fn,
        })

    pairs = sorted(
        zip(scores, labels, strict=True),
        key=lambda pair: pair[0],
        reverse=True,
    )

    if pairs[0][0] < 1.0:
        add_point(1.0)

    # Evaluate every distinct classification boundary.
    # Equal scores must be processed together.
    for threshold, batch in groupby(pairs, key=lambda pair: pair[0]):
        for _, label in batch:
            if label == SUSPICIOUS_LABEL:
                tp += 1
            else:
                fp += 1

        add_point(threshold)

    if pairs[-1][0] > 0.0:
        add_point(0.0)

    selected = max(
        curve,
        key=lambda point: (
            point["macro_f1"],
            point["suspicious_recall"],
            -point["fpr"],
            point["threshold"],
        ),
    )

    return {
        "method": "validation_exact_score_boundaries",
        "objective": "macro_f1_then_recall_then_lower_fpr",
        "selected_threshold": selected["threshold"],
        "selected_metrics": selected,
        "curve": curve,
    }
