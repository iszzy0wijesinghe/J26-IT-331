"""Ordered inputs for the candidate C1 soil-moisture model.

The producer must supply all keys. None means unavailable. A complete row
still requires upstream eligibility, unit, timing and context checks.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import Final

MODEL_VERSION: Final = "c1_xgboost_v2_realistic"
CLASS_NAMES: Final = ("CLEAN", "ANOMALY", "VALID_EVENT")
LABEL_MAPPING: Final = MappingProxyType({name: i for i, name in enumerate(CLASS_NAMES)})
FEATURE_NAMES: Final = (
    "value",
    "delta_prev_pct_per_min",
    "baseline_mean",
    "baseline_std",
    "value_minus_baseline",
    "stuck_run_len",
    "rain_15m_mm",
    "rain_1h_mm",
    "rain_3h_mm",
    "steps_since_rain",
    "n_neighbours_fresh",
    "neighbour_consensus_change",
    "target_minus_consensus",
    "neighbour_change_spread",
    "neighbour_rise_agree_frac",
    "device_voltage",
    "history_obs",
)
_COUNTS = frozenset({"stuck_run_len", "steps_since_rain", "n_neighbours_fresh", "history_obs"})
_NONNEGATIVE = _COUNTS | {
    "baseline_std",
    "rain_15m_mm",
    "rain_1h_mm",
    "rain_3h_mm",
    "neighbour_change_spread",
}


class IncompleteFeaturesError(ValueError):
    """The model cannot consume this row under the complete-input policy."""

    def __init__(self, missing: tuple[str, ...]) -> None:
        self.missing = missing
        super().__init__("Unavailable C1 inputs: " + ", ".join(missing))


def validate_manifest(manifest: Mapping[str, object]) -> None:
    """Check the input/output schema of a decoded V2 JSON manifest."""
    expected = {
        "model_version": MODEL_VERSION,
        "features": list(FEATURE_NAMES),
        "n_features": len(FEATURE_NAMES),
        "target_classes": list(CLASS_NAMES),
        "label_mapping": dict(LABEL_MAPPING),
    }
    for key, wanted in expected.items():
        actual = manifest.get(key)
        if type(actual) is not type(wanted) or actual != wanted:
            raise ValueError(f"Incompatible C1 manifest field: {key}")
    mapping = manifest["label_mapping"]
    if not isinstance(mapping, dict) or any(type(i) is not int for i in mapping.values()):
        raise ValueError("Expected integer indices in label_mapping")


def _number(name: str, raw: object) -> float | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        raise TypeError(f"{name} must be numeric or None")
    try:
        value = float(raw)
    except OverflowError as exc:
        raise ValueError(f"{name} is too large") from exc
    if not isfinite(value):
        raise ValueError(f"{name} must be finite")
    if name in _NONNEGATIVE and value < 0:
        raise ValueError(f"{name} must be nonnegative")
    if name in _COUNTS and not value.is_integer():
        raise ValueError(f"{name} must be an integer count")
    if name == "neighbour_rise_agree_frac" and not 0 <= value <= 1:
        raise ValueError(f"{name} must be in [0, 1]")
    return value


@dataclass(frozen=True, slots=True, init=False)
class C1FeatureRow:
    """Immutable snapshot. Identifiers and provenance stay with the observation."""

    values: tuple[float | None, ...]

    def __init__(self, features: Mapping[str, float | int | None]) -> None:
        source = dict(features)
        absent = [name for name in FEATURE_NAMES if name not in source]
        extra = [name for name in source if name not in FEATURE_NAMES]
        if absent or extra:
            raise ValueError(f"C1 schema mismatch: absent={absent}, unexpected={extra}")
        values = tuple(_number(name, source[name]) for name in FEATURE_NAMES)
        object.__setattr__(self, "values", values)

    @property
    def missing(self) -> tuple[str, ...]:
        pairs = zip(FEATURE_NAMES, self.values, strict=True)
        return tuple(name for name, value in pairs if value is None)

    def model_vector(self) -> tuple[float, ...]:
        """Return the full vector or fail before prediction. Never impute."""
        if missing := self.missing:
            raise IncompleteFeaturesError(missing)
        return tuple(value for value in self.values if value is not None)
