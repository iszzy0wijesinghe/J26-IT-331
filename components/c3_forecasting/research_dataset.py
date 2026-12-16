"""Retrospective supervised datasets for GeoNex C3."""

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

from components.c3_forecasting.feature_engineering import (
    FeatureValue,
)
from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from shared.enums import SourceOrigin

RESEARCH_DATASET_VERSION = "research-1.0.0"


@dataclass(frozen=True, slots=True)
class ResearchTrainingExample:
    """Supervised example derived from retrospective evidence."""

    zone_id: str

    sensor_instance_id: str

    family: str

    canonical_unit: str

    forecast_origin: datetime

    history_start: datetime

    requested_target_at: datetime

    actual_target_at: datetime

    requested_horizon_seconds: int

    actual_horizon_seconds: float

    alignment_error_seconds: float

    target_search_mature_at: datetime

    target_assumed_available_at: datetime

    target_imported_at: datetime

    target_value: float

    features: dict[str, FeatureValue]

    input_observation_ids: tuple[str, ...]

    target_observation_id: str

    target_dataset_id: str

    target_source_file_sha256: str

    feature_version: str

    registry_version: str

    calibration_version: str

    cross_sensor_version: str | None

    replay_policy_sha256: str

    feature_config_sha256: str

    registry_sha256: str

    source_origin: SourceOrigin = SourceOrigin.EXTERNAL

    assessment_context: str = "RETROSPECTIVE"

    dataset_version: str = RESEARCH_DATASET_VERSION

    production_approval: bool = False

    def __post_init__(self):

        for name in (
            "forecast_origin",
            "history_start",
            "requested_target_at",
            "actual_target_at",
            "target_search_mature_at",
            "target_assumed_available_at",
            "target_imported_at",
        ):
            validate_timestamp(
                getattr(self, name),
                name,
            )

        if self.history_start > self.forecast_origin:
            raise ValueError("Invalid historical input window")

        if self.actual_target_at <= self.forecast_origin:
            raise ValueError("Actual target must occur after origin")

        if self.requested_horizon_seconds <= 0:
            raise ValueError("Requested horizon must be positive")

        requested = (self.requested_target_at - self.forecast_origin).total_seconds()

        if requested != self.requested_horizon_seconds:
            raise ValueError("Requested horizon mismatch")

        actual = (self.actual_target_at - self.forecast_origin).total_seconds()

        if actual != self.actual_horizon_seconds:
            raise ValueError("Actual horizon mismatch")

        alignment = (self.actual_target_at - self.requested_target_at).total_seconds()

        if alignment != self.alignment_error_seconds:
            raise ValueError("Target alignment mismatch")

        if self.target_assumed_available_at < self.actual_target_at:
            raise ValueError("Invalid assumed target availability")

        if self.target_search_mature_at < self.target_assumed_available_at:
            raise ValueError("Invalid target search maturity")

        if self.target_imported_at < self.actual_target_at:
            raise ValueError("Invalid actual target import timestamp")

        if isinstance(self.target_value, bool) or not math.isfinite(self.target_value):
            raise ValueError("Research target must be finite")

        if self.target_observation_id in self.input_observation_ids:
            raise ValueError("Target observation appears in inputs")

        if len(set(self.input_observation_ids)) != len(self.input_observation_ids):
            raise ValueError("Duplicate input observation identities")

        if self.features.get("horizon_seconds") != self.requested_horizon_seconds:
            raise ValueError("Input horizon feature mismatch")

        for name, value in self.features.items():
            if name != "horizon_seconds" and not name.startswith(("sensor__", "context__")):
                raise ValueError(f"Unexpected research input feature: {name}")

            if value is not None and (isinstance(value, bool) or not math.isfinite(value)):
                raise ValueError(f"Invalid numerical feature: {name}")

        if (
            self.source_origin != SourceOrigin.EXTERNAL
            or self.assessment_context != "RETROSPECTIVE"
            or self.production_approval
        ):
            raise ValueError("Invalid research evidence context")


@dataclass(frozen=True, slots=True)
class ResearchTrainingDataset:
    """External retrospective research dataset."""

    label_cutoff: datetime

    examples: tuple[ResearchTrainingExample, ...]

    dataset_ids: tuple[str, ...]

    source_file_hashes: tuple[str, ...]

    replay_policy_sha256: str

    feature_config_sha256: str

    registry_sha256: str

    skipped_reasons: dict[str, int]

    dataset_version: str = RESEARCH_DATASET_VERSION

    source_origin: SourceOrigin = SourceOrigin.EXTERNAL

    assessment_context: str = "RETROSPECTIVE"

    production_approval: bool = False

    def __post_init__(self):

        validate_timestamp(
            self.label_cutoff,
            "label_cutoff",
        )

        if (
            self.source_origin != SourceOrigin.EXTERNAL
            or self.assessment_context != "RETROSPECTIVE"
            or self.production_approval
        ):
            raise ValueError("Invalid research dataset context")

        seen = set()

        for example in self.examples:
            if example.target_search_mature_at > self.label_cutoff:
                raise ValueError("Target search exceeds label cutoff")

            if (
                example.replay_policy_sha256 != self.replay_policy_sha256
                or example.registry_sha256 != self.registry_sha256
                or example.feature_config_sha256 != self.feature_config_sha256
            ):
                raise ValueError("Incompatible research policy metadata")

            key = (
                example.zone_id,
                example.sensor_instance_id,
                example.forecast_origin,
                example.requested_horizon_seconds,
            )

            if key in seen:
                raise ValueError("Duplicate research training example")

            seen.add(key)

    @property
    def total_examples(self) -> int:

        return len(self.examples)

    @property
    def exact_target_count(self) -> int:

        return sum(example.alignment_error_seconds == 0 for example in self.examples)

    @property
    def aligned_target_count(self) -> int:

        return self.total_examples - self.exact_target_count

    def summary(self) -> dict:

        target_counts = Counter(example.target_observation_id for example in self.examples)

        return {
            "dataset_version": self.dataset_version,
            "source_origin": self.source_origin.value,
            "assessment_context": (self.assessment_context),
            "label_cutoff": (self.label_cutoff.isoformat()),
            "dataset_ids": list(self.dataset_ids),
            "source_file_hashes": list(self.source_file_hashes),
            "total_examples": self.total_examples,
            "exact_targets": self.exact_target_count,
            "irregular_targets": self.aligned_target_count,
            "unique_target_observations": len(target_counts),
            "repeated_target_uses": sum(count - 1 for count in target_counts.values()),
            "examples_by_family": dict(Counter(example.family for example in self.examples)),
            "examples_by_horizon": dict(
                Counter(example.requested_horizon_seconds for example in self.examples)
            ),
            "replay_policy_sha256": (self.replay_policy_sha256),
            "feature_config_sha256": (self.feature_config_sha256),
            "registry_sha256": self.registry_sha256,
            "skipped_reasons": self.skipped_reasons,
            "production_approval": False,
        }
