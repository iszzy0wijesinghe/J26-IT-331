"""Chronological splitting of retrospective C3 datasets."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timedelta

from components.c3_forecasting.dataset_split_config import (
    DatasetSplitConfig,
    load_dataset_split_config,
)
from components.c3_forecasting.research_dataset import (
    ResearchTrainingDataset,
    ResearchTrainingExample,
)


@dataclass(frozen=True, slots=True)
class ResearchPartition:
    name: str
    examples: tuple[ResearchTrainingExample, ...]

    @property
    def total_examples(self) -> int:
        return len(self.examples)

    @property
    def unique_origins(self) -> int:
        return len({item.forecast_origin for item in self.examples})

    @property
    def unique_targets(self) -> int:
        return len({item.target_observation_id for item in self.examples})

    def summary(self) -> dict:
        return {
            "name": self.name,
            "total_examples": self.total_examples,
            "unique_origins": self.unique_origins,
            "unique_targets": self.unique_targets,
            "examples_by_family": dict(Counter(item.family for item in self.examples)),
            "examples_by_horizon": dict(
                Counter(item.requested_horizon_seconds for item in self.examples)
            ),
        }


@dataclass(frozen=True, slots=True)
class PurgedResearchExample:
    example: ResearchTrainingExample
    reason: str


@dataclass(frozen=True, slots=True)
class ResearchDatasetSplit:
    dataset: ResearchTrainingDataset
    split_version: str
    validation_start: datetime
    test_start: datetime
    embargo_seconds: int
    train: ResearchPartition
    validation: ResearchPartition
    test: ResearchPartition
    purged: tuple[PurgedResearchExample, ...]

    @property
    def total_retained(self) -> int:
        return self.train.total_examples + self.validation.total_examples + self.test.total_examples

    @property
    def total_purged(self) -> int:
        return len(self.purged)

    def summary(self) -> dict:
        return {
            "split_version": self.split_version,
            "dataset_version": self.dataset.dataset_version,
            "assessment_context": "RETROSPECTIVE",
            "source_origin": "EXTERNAL",
            "validation_start": (self.validation_start.isoformat()),
            "test_start": self.test_start.isoformat(),
            "embargo_seconds": self.embargo_seconds,
            "original_examples": (self.dataset.total_examples),
            "retained_examples": self.total_retained,
            "purged_examples": self.total_purged,
            "purge_reasons": dict(Counter(item.reason for item in self.purged)),
            "train": self.train.summary(),
            "validation": self.validation.summary(),
            "test": self.test.summary(),
            "production_approval": False,
        }


def validate_research_split(
    split: ResearchDatasetSplit,
) -> None:
    """Verify accounting, boundaries and target separation."""

    if split.embargo_seconds < 0:
        raise ValueError("Negative embargo")

    if not (split.validation_start < split.test_start <= split.dataset.label_cutoff):
        raise ValueError("Invalid partition boundaries")

    embargo = timedelta(seconds=split.embargo_seconds)

    train_limit = split.validation_start - embargo

    validation_limit = split.test_start - embargo

    seen_examples = set()
    seen_targets = set()

    def key(example):
        return (
            example.zone_id,
            example.sensor_instance_id,
            example.forecast_origin,
            example.requested_horizon_seconds,
        )

    original = {key(item): item for item in split.dataset.examples}

    for name, partition in (
        ("train", split.train),
        ("validation", split.validation),
        ("test", split.test),
    ):
        if partition.name != name:
            raise ValueError("Partition identity mismatch")

        if not partition.examples:
            raise ValueError(f"Empty partition: {name}")

        partition_targets = set()

        for item in partition.examples:
            item_key = key(item)

            if item_key in seen_examples:
                raise ValueError("Duplicate partition example")

            if original.get(item_key) != item:
                raise ValueError("Partition differs from original dataset")

            seen_examples.add(item_key)

            partition_targets.add(item.target_observation_id)

            origin = item.forecast_origin
            maturity = item.target_search_mature_at

            if name == "train":
                if origin >= train_limit or maturity >= train_limit:
                    raise ValueError("Training boundary leakage")

            elif name == "validation":
                if (
                    origin < split.validation_start
                    or origin >= validation_limit
                    or maturity >= validation_limit
                ):
                    raise ValueError("Validation boundary leakage")

            elif origin < split.test_start:
                raise ValueError("Test origin precedes test boundary")

        if seen_targets & partition_targets:
            raise ValueError("Target observation shared across partitions")

        seen_targets.update(partition_targets)

    for purged in split.purged:
        item_key = key(purged.example)

        if item_key in seen_examples:
            raise ValueError("Duplicate purged or retained example")

        if original.get(item_key) != purged.example:
            raise ValueError("Unknown purged example")

        seen_examples.add(item_key)

    if seen_examples != set(original):
        raise ValueError("Dataset accounting mismatch")


class ResearchChronologicalSplitter:
    """Split by forecast origin and purge unsafe targets."""

    def __init__(
        self,
        config: DatasetSplitConfig | None = None,
    ) -> None:
        self.config = config if config is not None else load_dataset_split_config()

    def split(
        self,
        dataset: ResearchTrainingDataset,
    ) -> ResearchDatasetSplit:

        origins = sorted({item.forecast_origin for item in dataset.examples})

        count = len(origins)

        if count < 3:
            raise ValueError("At least three forecast origins required")

        train_end = min(
            max(
                1,
                int(count * self.config.train_fraction),
            ),
            count - 2,
        )

        validation_end = min(
            train_end
            + max(
                1,
                int(count * self.config.validation_fraction),
            ),
            count - 1,
        )

        validation_start = origins[train_end]
        test_start = origins[validation_end]

        embargo = timedelta(seconds=self.config.embargo_seconds)

        train_limit = validation_start - embargo
        validation_limit = test_start - embargo

        train = []
        validation = []
        test = []
        purged = []

        ordered = sorted(
            dataset.examples,
            key=lambda item: (
                item.forecast_origin,
                item.zone_id,
                item.sensor_instance_id,
                item.requested_horizon_seconds,
            ),
        )

        for item in ordered:
            origin = item.forecast_origin
            maturity = item.target_search_mature_at

            if origin < validation_start:
                if origin >= train_limit or maturity >= train_limit:
                    purged.append(
                        PurgedResearchExample(
                            item,
                            "training_boundary_overlap",
                        )
                    )
                else:
                    train.append(item)

            elif origin < test_start:
                if origin >= validation_limit or maturity >= validation_limit:
                    purged.append(
                        PurgedResearchExample(
                            item,
                            "validation_boundary_overlap",
                        )
                    )
                else:
                    validation.append(item)

            else:
                test.append(item)

        # Later partitions have priority when an
        # actual target appears in multiple partitions.

        test_targets = {item.target_observation_id for item in test}

        def remove_shared(items, blocked_targets):
            retained = []

            for item in items:
                if item.target_observation_id in blocked_targets:
                    purged.append(
                        PurgedResearchExample(
                            item,
                            "cross_partition_target_reuse",
                        )
                    )
                else:
                    retained.append(item)

            return retained

        validation = remove_shared(
            validation,
            test_targets,
        )

        validation_targets = {item.target_observation_id for item in validation}

        train = remove_shared(
            train,
            validation_targets | test_targets,
        )

        for name, items in (
            ("train", train),
            ("validation", validation),
            ("test", test),
        ):
            if len(items) < self.config.minimum_examples_per_split:
                raise ValueError(f"Insufficient {name} examples after research purging")

        result = ResearchDatasetSplit(
            dataset=dataset,
            split_version=self.config.split_version,
            validation_start=validation_start,
            test_start=test_start,
            embargo_seconds=(self.config.embargo_seconds),
            train=ResearchPartition("train", tuple(train)),
            validation=ResearchPartition("validation", tuple(validation)),
            test=ResearchPartition("test", tuple(test)),
            purged=tuple(purged),
        )

        validate_research_split(result)

        return result
