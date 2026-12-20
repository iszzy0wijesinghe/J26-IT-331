"""Feature preprocessing for C4 behavioral ML (Part 6).

Pure-Python, JSON-serializable preprocessing so training and inference
share one artifact and no pickle/joblib is required. Fit statistics are
computed on TRAINING data only.

Pipeline:

1. Validate feature dict against FEATURE_SCHEMA_VERSION.
2. Numeric features: impute missing with training median, then
   standardize (z-score) using training mean/std. Zero-variance features
   get std=1 to avoid division by zero.
3. Categorical ``operating_mode``: one-hot over the known GeoNex modes
   plus an OTHER bucket.

Output vector layout (fixed, versioned)::

    [ standardized NUMERIC_FEATURES... , onehot(DEEP_SLEEP..EMERGENCY, OTHER) ]

The preprocessor round-trips through ``to_dict``/``from_dict`` JSON so it
can be stored alongside the model artifact and verified for integrity.
"""

from __future__ import annotations

import math
import statistics
from dataclasses import dataclass, field
from typing import Any

from components.c4_trust.behavioral_features import (
    CATEGORICAL_FEATURES,
    FEATURE_SCHEMA_VERSION,
    NUMERIC_FEATURES,
)
from shared.enums import OperatingMode

PREPROCESSING_VERSION = "c4prep/1.0"

KNOWN_MODES: tuple[str, ...] = tuple(m.value for m in OperatingMode) + ("OTHER",)


class PreprocessingError(ValueError):
    """Raised on schema/version/feature-vector violations."""


def _finite_or_none(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


@dataclass
class FeaturePreprocessor:
    """Fit-once, transform-many preprocessor (train/inference consistent)."""

    medians: dict[str, float] = field(default_factory=dict)
    means: dict[str, float] = field(default_factory=dict)
    stds: dict[str, float] = field(default_factory=dict)
    fitted: bool = False

    # -- fitting ---------------------------------------------------------

    def fit(self, feature_dicts: list[dict[str, Any]]) -> FeaturePreprocessor:
        if not feature_dicts:
            raise PreprocessingError("cannot fit on empty data")
        columns: dict[str, list[float]] = {name: [] for name in NUMERIC_FEATURES}
        for fd in feature_dicts:
            self._check_schema(fd)
            for name in NUMERIC_FEATURES:
                value = _finite_or_none(fd.get(name))
                if value is not None:
                    columns[name].append(value)
        for name in NUMERIC_FEATURES:
            values = columns[name]
            if values:
                self.medians[name] = statistics.median(values)
                self.means[name] = statistics.fmean(values)
                self.stds[name] = (
                    statistics.pstdev(values) or 1.0
                )
            else:
                # Feature entirely absent in training: impute 0 after
                # standardization (mean=0, std=1).
                self.medians[name] = 0.0
                self.means[name] = 0.0
                self.stds[name] = 1.0
        self.fitted = True
        return self

    # -- transform ---------------------------------------------------------

    def transform(self, feature_dict: dict[str, Any]) -> list[float]:
        self._check_schema(feature_dict)
        if not self.fitted:
            raise PreprocessingError("preprocessor is not fitted")
        vector: list[float] = []
        for name in NUMERIC_FEATURES:
            raw = _finite_or_none(feature_dict.get(name))
            if raw is None:
                raw = self.medians[name]
            vector.append((raw - self.means[name]) / self.stds[name])
        mode = feature_dict.get("operating_mode")
        mode_key = mode if mode in KNOWN_MODES else "OTHER"
        for candidate in KNOWN_MODES:
            vector.append(1.0 if candidate == mode_key else 0.0)
        return vector

    @property
    def vector_size(self) -> int:
        return len(NUMERIC_FEATURES) + len(KNOWN_MODES)

    # -- schema ------------------------------------------------------------

    @staticmethod
    def _check_schema(feature_dict: dict[str, Any]) -> None:
        version = feature_dict.get("schema_version")
        if version != FEATURE_SCHEMA_VERSION:
            raise PreprocessingError(
                f"unsupported feature schema: {version!r} "
                f"(expected {FEATURE_SCHEMA_VERSION!r})"
            )
        for name in NUMERIC_FEATURES:
            if name not in feature_dict:
                raise PreprocessingError(f"missing feature: {name}")
        for name in CATEGORICAL_FEATURES:
            if name not in feature_dict:
                raise PreprocessingError(f"missing feature: {name}")

    # -- serialization -------------------------------------------------------

    def to_dict(self) -> dict[str, Any]:
        return {
            "preprocessing_version": PREPROCESSING_VERSION,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "numeric_features": list(NUMERIC_FEATURES),
            "modes": list(KNOWN_MODES),
            "medians": self.medians,
            "means": self.means,
            "stds": self.stds,
            "fitted": self.fitted,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> FeaturePreprocessor:
        if data.get("preprocessing_version") != PREPROCESSING_VERSION:
            raise PreprocessingError("unsupported preprocessing version")
        if data.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
            raise PreprocessingError("unsupported feature schema version")
        if data.get("numeric_features") != list(NUMERIC_FEATURES):
            raise PreprocessingError("numeric feature list mismatch")
        prep = cls(
            medians={k: float(v) for k, v in data["medians"].items()},
            means={k: float(v) for k, v in data["means"].items()},
            stds={k: float(v) for k, v in data["stds"].items()},
            fitted=bool(data.get("fitted", False)),
        )
        return prep
