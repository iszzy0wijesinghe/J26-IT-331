"""Pure-Python classification metrics for C4 behavioral evaluation (Part 6).

Computes the metric set required by the C4 research guide: accuracy,
precision/recall/F1 (per class and macro), balanced accuracy, confusion
matrix, FPR/FNR, suspicious-class recall, ROC-AUC and PR-AUC, plus
inference latency. No third-party dependencies.
"""

from __future__ import annotations

import statistics
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

SUSPICIOUS = "SUSPICIOUS"
TRUSTED = "TRUSTED"


@dataclass(frozen=True)
class ClassificationMetrics:
    n: int
    accuracy: float
    balanced_accuracy: float
    macro_f1: float
    per_class: dict[str, dict[str, float]]
    confusion: dict[str, dict[str, int]]
    fpr: float  # suspicious-as-positive false positive rate
    fnr: float  # suspicious false negative rate
    suspicious_recall: float
    roc_auc: float | None
    pr_auc: float | None
    labels: tuple[str, ...] = (TRUSTED, SUSPICIOUS)

    def to_dict(self) -> dict[str, Any]:
        return {
            "n": self.n,
            "accuracy": self.accuracy,
            "balanced_accuracy": self.balanced_accuracy,
            "macro_f1": self.macro_f1,
            "per_class": self.per_class,
            "confusion": self.confusion,
            "fpr": self.fpr,
            "fnr": self.fnr,
            "suspicious_recall": self.suspicious_recall,
            "roc_auc": self.roc_auc,
            "pr_auc": self.pr_auc,
        }


def _prf(tp: int, fp: int, fn: int) -> tuple[float, float, float]:
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = (
        2 * precision * recall / (precision + recall)
        if (precision + recall)
        else 0.0
    )
    return precision, recall, f1


def confusion_matrix(
    y_true: list[str], y_pred: list[str], labels: tuple[str, ...]
) -> dict[str, dict[str, int]]:
    matrix = {t: {p: 0 for p in labels} for t in labels}
    for t, p in zip(y_true, y_pred, strict=False):
        matrix[t][p] = matrix[t].get(p, 0) + 1
    return matrix


def classification_metrics(
    y_true: list[str],
    y_pred: list[str],
    *,
    scores: list[float] | None = None,
    positive_label: str = SUSPICIOUS,
) -> ClassificationMetrics:
    """Compute metrics treating ``positive_label`` as the positive class."""
    if not y_true or len(y_true) != len(y_pred):
        raise ValueError("y_true and y_pred must be non-empty and equal length")
    # Always include the positive class so per-class metrics and the
    # confusion matrix have a stable shape even when a split contains no
    # positive (or no negative) examples.
    labels = tuple(sorted(set(y_true) | set(y_pred) | {positive_label}))
    matrix = confusion_matrix(y_true, y_pred, labels)

    n = len(y_true)
    correct = sum(1 for t, p in zip(y_true, y_pred, strict=False) if t == p)
    accuracy = correct / n

    per_class: dict[str, dict[str, float]] = {}
    f1s = []
    recalls = []
    for label in labels:
        tp = matrix[label][label]
        fp = sum(matrix[o][label] for o in labels if o != label)
        fn = sum(matrix[label][o] for o in labels if o != label)
        precision, recall, f1 = _prf(tp, fp, fn)
        per_class[label] = {
            "precision": precision,
            "recall": recall,
            "f1": f1,
            "support": tp + fn,
        }
        f1s.append(f1)
        recalls.append(recall)

    macro_f1 = sum(f1s) / len(f1s) if f1s else 0.0
    balanced_accuracy = sum(recalls) / len(recalls) if recalls else 0.0

    # Positive-class (suspicious) error rates.
    pos = positive_label
    tp = matrix[pos][pos]
    fp = sum(matrix[o][pos] for o in labels if o != pos)
    fn = sum(matrix[pos][o] for o in labels if o != pos)
    tn = sum(
        matrix[o][p]
        for o in labels
        if o != pos
        for p in labels
        if p != pos
    )
    fpr = fp / (fp + tn) if (fp + tn) else 0.0
    fnr = fn / (fn + tp) if (fn + tp) else 0.0
    suspicious_recall = per_class.get(pos, {}).get("recall", 0.0)

    roc_auc = average_precision_roc(y_true, scores, pos) if scores else None
    pr_auc = average_precision(y_true, scores, pos) if scores else None

    return ClassificationMetrics(
        n=n,
        accuracy=accuracy,
        balanced_accuracy=balanced_accuracy,
        macro_f1=macro_f1,
        per_class=per_class,
        confusion=matrix,
        fpr=fpr,
        fnr=fnr,
        suspicious_recall=suspicious_recall,
        roc_auc=roc_auc,
        pr_auc=pr_auc,
        labels=labels,
    )


def _binary_labels(y_true: list[str], positive: str) -> list[int]:
    return [1 if y == positive else 0 for y in y_true]


def average_precision_roc(
    y_true: list[str], scores: list[float], positive: str
) -> float | None:
    """ROC-AUC via rank statistic (Mann-Whitney U)."""
    y = _binary_labels(y_true, positive)
    pairs = sorted(zip(scores, y, strict=False), key=lambda t: t[0])
    n_pos = sum(y)
    n_neg = len(y) - n_pos
    if not n_pos or not n_neg:
        return None
    # Assign average ranks for ties.
    ranks = [0.0] * len(pairs)
    i = 0
    while i < len(pairs):
        j = i
        while j + 1 < len(pairs) and pairs[j + 1][0] == pairs[i][0]:
            j += 1
        avg_rank = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[k] = avg_rank
        i = j + 1
    rank_sum_pos = sum(r for r, (_, yy) in zip(ranks, pairs, strict=False) if yy == 1)
    auc = (rank_sum_pos - n_pos * (n_pos + 1) / 2.0) / (n_pos * n_neg)
    return auc


def average_precision(
    y_true: list[str], scores: list[float], positive: str
) -> float | None:
    """Average precision with equal scores processed as one group."""
    if len(y_true) != len(scores):
        raise ValueError("Labels and scores have different lengths")

    pairs = sorted(
        zip(scores, y_true, strict=True),
        key=lambda pair: pair[0],
        reverse=True,
    )

    n_pos = sum(label == positive for label in y_true)

    if not n_pos:
        return None

    tp = 0
    fp = 0
    ap = 0.0
    index = 0

    while index < len(pairs):
        score = pairs[index][0]
        group_tp = 0

        while index < len(pairs) and pairs[index][0] == score:
            if pairs[index][1] == positive:
                tp += 1
                group_tp += 1
            else:
                fp += 1

            index += 1

        ap += (group_tp / n_pos) * (tp / (tp + fp))

    return ap


@dataclass(frozen=True)
class InferenceBenchmark:
    n: int
    mean_ms: float
    p50_ms: float
    p95_ms: float
    max_ms: float

    def to_dict(self) -> dict[str, float]:
        return {
            "n": self.n,
            "mean_ms": self.mean_ms,
            "p50_ms": self.p50_ms,
            "p95_ms": self.p95_ms,
            "max_ms": self.max_ms,
        }


def benchmark_inference(
    predict_fn: Callable[[list[float]], float],
    vectors: list[list[float]],
    *,
    repeats: int = 3,
) -> InferenceBenchmark:
    """Measure per-call inference latency in milliseconds."""
    if not vectors:
        raise ValueError("no vectors to benchmark")
    timings: list[float] = []
    for _ in range(repeats):
        for v in vectors:
            t0 = time.perf_counter()
            predict_fn(v)
            timings.append((time.perf_counter() - t0) * 1000.0)
    timings.sort()
    n = len(timings)

    def pct(p: float) -> float:
        return timings[min(n - 1, int(p * n))]

    return InferenceBenchmark(
        n=n,
        mean_ms=statistics.fmean(timings),
        p50_ms=pct(0.50),
        p95_ms=pct(0.95),
        max_ms=timings[-1],
    )
