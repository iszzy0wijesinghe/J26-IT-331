"""Chronological and leakage-controlled dataset splitting."""

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from components.c3_forecasting.dataset_builder import (
    TrainingDataset,
    TrainingExample,
)
from components.c3_forecasting.dataset_split_config import (
    DatasetSplitConfig,
    load_dataset_split_config,
)
from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from shared.enums import SourceOrigin


@dataclass(frozen=True, slots=True)
class DatasetPartition:
    """One chronological dataset partition."""

    name: str

    examples: tuple[TrainingExample, ...]

    @property
    def total_examples(self) -> int:

        return len(self.examples)

    @property
    def unique_origins(self) -> int:

        return len({example.forecast_origin for example in self.examples})

    @property
    def first_origin(self) -> datetime | None:

        return min(
            (example.forecast_origin for example in self.examples),
            default=None,
        )

    @property
    def last_origin(self) -> datetime | None:

        return max(
            (example.forecast_origin for example in self.examples),
            default=None,
        )

    def summary(self) -> dict:

        return {
            "name": self.name,
            "total_examples": self.total_examples,
            "unique_origins": self.unique_origins,
            "first_origin": (
                self.first_origin.isoformat() if self.first_origin is not None else None
            ),
            "last_origin": (self.last_origin.isoformat() if self.last_origin is not None else None),
            "examples_by_family": dict(Counter(example.family for example in self.examples)),
            "examples_by_horizon": dict(
                Counter(example.horizon_seconds for example in self.examples)
            ),
        }


@dataclass(frozen=True, slots=True)
class DatasetSplit:
    """Chronological training and evaluation partitions."""

    split_version: str

    dataset_version: str

    source_origin: SourceOrigin

    label_cutoff: datetime

    validation_start: datetime

    test_start: datetime

    embargo_seconds: int

    original_example_count: int

    train: DatasetPartition

    validation: DatasetPartition

    test: DatasetPartition

    purged_examples: tuple[TrainingExample, ...]

    purge_reasons: dict[str, int]

    @property
    def total_retained(self) -> int:

        return self.train.total_examples + self.validation.total_examples + self.test.total_examples

    @property
    def total_purged(self) -> int:

        return len(self.purged_examples)

    def summary(self) -> dict:

        return {
            "split_version": self.split_version,
            "dataset_version": self.dataset_version,
            "source_origin": self.source_origin.value,
            "label_cutoff": (self.label_cutoff.isoformat()),
            "validation_start": (self.validation_start.isoformat()),
            "test_start": (self.test_start.isoformat()),
            "embargo_seconds": self.embargo_seconds,
            "original_examples": (self.original_example_count),
            "retained_examples": self.total_retained,
            "purged_examples": self.total_purged,
            "purge_reasons": self.purge_reasons,
            "train": self.train.summary(),
            "validation": self.validation.summary(),
            "test": self.test.summary(),
        }


def validate_training_example(
    example: TrainingExample,
    label_cutoff: datetime,
) -> None:
    """Reject invalid supervised learning examples."""

    for name in (
        "forecast_origin",
        "target_at",
        "target_available_at",
        "target_stored_at",
    ):
        validate_timestamp(
            getattr(example, name),
            name,
        )

    if example.target_at <= example.forecast_origin:
        raise ValueError("Target must occur after forecast origin")

    if example.target_available_at < example.target_at:
        raise ValueError("Target availability precedes observation")

    if example.target_stored_at < example.target_available_at:
        raise ValueError("Target persistence precedes availability")

    if example.target_stored_at > label_cutoff:
        raise ValueError("Target persisted after dataset cutoff")

    if (example.target_at - example.forecast_origin).total_seconds() != example.horizon_seconds:
        raise ValueError("Target timestamp and horizon mismatch")

    if example.target_event_id in example.input_event_ids:
        raise ValueError("Target evidence appears in input evidence")

    if not math.isfinite(example.target_value):
        raise ValueError("Target value must be finite")

    if example.features.get("horizon_seconds") != example.horizon_seconds:
        raise ValueError("Horizon feature does not match metadata")


class ChronologicalDatasetSplitter:
    """Split examples without mixing future target evidence."""

    def __init__(
        self,
        config: DatasetSplitConfig | None = None,
    ) -> None:

        self.config = config if config is not None else load_dataset_split_config()

    def split(
        self,
        dataset: TrainingDataset,
    ) -> DatasetSplit:
        """Create chronological partitions."""

        validate_timestamp(
            dataset.label_cutoff,
            "label_cutoff",
        )

        if not dataset.examples:
            raise ValueError("Cannot split an empty dataset")

        seen_keys = set()

        for example in dataset.examples:
            validate_training_example(
                example,
                dataset.label_cutoff,
            )

            if example.source_origin != dataset.source_origin:
                raise ValueError("Mixed dataset source origins")

            if example.dataset_version != dataset.dataset_version:
                raise ValueError("Mixed dataset versions")

            key = (
                example.zone_id,
                example.sensor_instance_id,
                example.forecast_origin,
                example.horizon_seconds,
            )

            if key in seen_keys:
                raise ValueError(f"Duplicate training example: {key}")

            seen_keys.add(key)

        origins = sorted({example.forecast_origin for example in dataset.examples})

        number_of_origins = len(origins)

        if number_of_origins < 3:
            raise ValueError("At least three distinct forecast origins are required")

        train_end_index = max(
            1,
            int(number_of_origins * self.config.train_fraction),
        )

        train_end_index = min(
            train_end_index,
            number_of_origins - 2,
        )

        validation_count = max(
            1,
            int(number_of_origins * self.config.validation_fraction),
        )

        validation_end_index = min(
            train_end_index + validation_count,
            number_of_origins - 1,
        )

        validation_start = origins[train_end_index]

        test_start = origins[validation_end_index]

        embargo = timedelta(seconds=self.config.embargo_seconds)

        training_boundary = validation_start - embargo

        validation_boundary = test_start - embargo

        training = []

        validation = []

        testing = []

        purged = []

        reasons = Counter()

        ordered = sorted(
            dataset.examples,
            key=lambda example: (
                example.forecast_origin,
                example.zone_id,
                example.sensor_instance_id,
                example.horizon_seconds,
            ),
        )

        for example in ordered:
            origin = example.forecast_origin

            label_ready_at = example.target_stored_at

            if origin < validation_start:
                if origin >= training_boundary or label_ready_at >= training_boundary:
                    purged.append(example)

                    reasons["training_boundary_overlap"] += 1

                    continue

                training.append(example)

            elif origin < test_start:
                if origin >= validation_boundary or label_ready_at >= validation_boundary:
                    purged.append(example)

                    reasons["validation_boundary_overlap"] += 1

                    continue

                validation.append(example)

            else:
                testing.append(example)

        partitions = {
            "train": training,
            "validation": validation,
            "test": testing,
        }

        for name, examples in partitions.items():
            if len(examples) < self.config.minimum_examples_per_split:
                raise ValueError(
                    f"Insufficient examples in {name} after boundary purging: {len(examples)}"
                )

        return DatasetSplit(
            split_version=(self.config.split_version),
            dataset_version=(dataset.dataset_version),
            source_origin=dataset.source_origin,
            label_cutoff=dataset.label_cutoff,
            validation_start=validation_start,
            test_start=test_start,
            embargo_seconds=(self.config.embargo_seconds),
            original_example_count=(dataset.total_examples),
            train=DatasetPartition(
                name="train",
                examples=tuple(training),
            ),
            validation=DatasetPartition(
                name="validation",
                examples=tuple(validation),
            ),
            test=DatasetPartition(
                name="test",
                examples=tuple(testing),
            ),
            purged_examples=tuple(purged),
            purge_reasons=dict(reasons),
        )
