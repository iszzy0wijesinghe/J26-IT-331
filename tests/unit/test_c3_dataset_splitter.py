"""Tests for C3 chronological splitting and dataset export."""

import csv
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.dataset_builder import (
    TrainingDataset,
    TrainingExample,
)
from components.c3_forecasting.dataset_exporter import (
    DatasetExporter,
    collect_feature_columns,
    sha256_file,
)
from components.c3_forecasting.dataset_split_config import (
    DatasetSplitConfig,
    load_dataset_split_config,
)
from components.c3_forecasting.dataset_splitter import (
    ChronologicalDatasetSplitter,
)
from shared.enums import SourceOrigin

START = datetime(
    2026,
    1,
    1,
    8,
    0,
    tzinfo=UTC,
)

CUTOFF = START + timedelta(days=10)

SOURCE = SourceOrigin.SYNTHETIC


def make_example(
    index,
    *,
    horizon=900,
    persistence_delay=10,
    sensor_id="SM-TEST-001",
    target_value=0.65,
):

    origin = START + timedelta(hours=index)

    target = origin + timedelta(seconds=horizon)

    available = target + timedelta(seconds=5)

    stored = available + timedelta(seconds=persistence_delay)

    return TrainingExample(
        zone_id="TEST-Z01",
        sensor_instance_id=sensor_id,
        family="soil_moisture",
        canonical_unit="fraction",
        source_origin=SOURCE,
        forecast_origin=origin,
        target_at=target,
        target_available_at=available,
        target_stored_at=stored,
        horizon_seconds=horizon,
        features={
            "sensor__latest_value": 0.50,
            "sensor__w3600s_mean": 0.48,
            "sensor__optional_feature": None,
            "horizon_seconds": horizon,
        },
        target_value=target_value,
        input_event_ids=(f"INPUT:{index}:{sensor_id}",),
        target_event_id=(f"TARGET:{index}:{sensor_id}:{horizon}"),
        dataset_version="1.0.0",
        feature_version="1.0.0",
        registry_version="1.0.0",
        calibration_version="test-v1",
        cross_sensor_version=None,
    )


def make_dataset(examples=None):

    return TrainingDataset(
        dataset_version="1.0.0",
        label_cutoff=CUTOFF,
        source_origin=SOURCE,
        examples=(
            tuple(make_example(index) for index in range(20))
            if examples is None
            else tuple(examples)
        ),
        skipped_reasons={},
    )


def make_config(**overrides):

    data = load_dataset_split_config().model_dump()

    data.update(overrides)

    return DatasetSplitConfig.model_validate(data)


def split_dataset(
    examples=None,
    config=None,
):

    return ChronologicalDatasetSplitter(config=config).split(make_dataset(examples))


def test_default_configuration():

    config = load_dataset_split_config()

    assert config.train_fraction == 0.70

    assert config.validation_fraction == 0.15

    assert config.test_fraction == 0.15


def test_invalid_split_fractions():

    with pytest.raises(ValidationError):
        make_config(train_fraction=0.80)


def test_negative_embargo():

    with pytest.raises(ValidationError):
        make_config(embargo_seconds=-1)


def test_purging_cannot_be_disabled():

    with pytest.raises(ValidationError):
        make_config(purge_cross_boundary_targets=False)


def test_default_partition_counts():

    result = split_dataset()

    assert result.train.total_examples == 14

    assert result.validation.total_examples == 3

    assert result.test.total_examples == 3


def test_chronological_order():

    result = split_dataset()

    assert result.train.last_origin < result.validation.first_origin

    assert result.validation.last_origin < result.test.first_origin


def test_unsorted_input():

    examples = [make_example(index) for index in reversed(range(20))]

    result = split_dataset(examples)

    assert result.train.first_origin == START


def test_shared_origin_not_split():

    examples = [
        make_example(
            index,
            sensor_id=sensor,
        )
        for index in range(20)
        for sensor in (
            "SM-001",
            "SM-002",
        )
    ]

    result = split_dataset(examples)

    train_origins = {example.forecast_origin for example in result.train.examples}

    validation_origins = {example.forecast_origin for example in result.validation.examples}

    test_origins = {example.forecast_origin for example in result.test.examples}

    assert train_origins.isdisjoint(validation_origins)

    assert validation_origins.isdisjoint(test_origins)

    assert train_origins.isdisjoint(test_origins)


def test_training_target_overlap_purged():

    examples = [make_example(index) for index in range(20)]

    examples[13] = make_example(
        13,
        horizon=7200,
    )

    result = split_dataset(examples)

    assert result.train.total_examples == 13

    assert result.total_purged == 1

    assert result.purge_reasons["training_boundary_overlap"] == 1


def test_validation_target_overlap_purged():

    examples = [make_example(index) for index in range(20)]

    examples[16] = make_example(
        16,
        horizon=7200,
    )

    result = split_dataset(examples)

    assert result.validation.total_examples == 2

    assert result.total_purged == 1


def test_late_target_persistence_purged():

    examples = [make_example(index) for index in range(20)]

    examples[13] = make_example(
        13,
        persistence_delay=3600,
    )

    result = split_dataset(examples)

    assert result.total_purged == 1

    assert result.train.total_examples == 13


def test_embargo():

    config = make_config(embargo_seconds=3600)

    result = split_dataset(config=config)

    assert result.train.total_examples == 13

    assert result.validation.total_examples == 2

    assert result.total_purged == 2


def test_total_accounting():

    result = split_dataset()

    assert result.total_retained + result.total_purged == result.original_example_count


def test_empty_dataset():

    with pytest.raises(ValueError):
        split_dataset([])


def test_insufficient_unique_origins():

    examples = [
        make_example(0),
        make_example(1),
    ]

    with pytest.raises(ValueError):
        split_dataset(examples)


def test_insufficient_partition_examples():

    config = make_config(minimum_examples_per_split=5)

    with pytest.raises(ValueError):
        split_dataset(config=config)


def test_duplicate_example_rejected():

    examples = [make_example(index) for index in range(20)]

    examples.append(examples[0])

    with pytest.raises(ValueError):
        split_dataset(examples)


def test_mixed_sources_rejected():

    examples = [make_example(index) for index in range(20)]

    examples[0] = replace(
        examples[0],
        source_origin=(SourceOrigin.PHYSICAL_DEMO),
    )

    with pytest.raises(ValueError):
        split_dataset(examples)


def test_invalid_target_timestamp():

    examples = [make_example(index) for index in range(20)]

    examples[0] = replace(
        examples[0],
        target_at=START,
    )

    with pytest.raises(ValueError):
        split_dataset(examples)


def test_target_in_inputs_rejected():

    examples = [make_example(index) for index in range(20)]

    examples[0] = replace(
        examples[0],
        input_event_ids=(examples[0].target_event_id,),
    )

    with pytest.raises(ValueError):
        split_dataset(examples)


def test_non_finite_target_rejected():

    examples = [make_example(index) for index in range(20)]

    examples[0] = replace(
        examples[0],
        target_value=float("nan"),
    )

    with pytest.raises(ValueError):
        split_dataset(examples)


def test_invalid_horizon_metadata():

    examples = [make_example(index) for index in range(20)]

    examples[0] = replace(
        examples[0],
        horizon_seconds=1800,
    )

    with pytest.raises(ValueError):
        split_dataset(examples)


def test_summary():

    result = split_dataset()

    summary = result.summary()

    assert summary["original_examples"] == 20

    assert summary["retained_examples"] == 20

    assert summary["train"]["total_examples"] == 14


def test_feature_columns_sorted():

    columns = collect_feature_columns([make_example(0)])

    assert columns == tuple(sorted(columns))

    assert len(columns) == 4


def test_metadata_feature_collision():

    example = make_example(0)

    example = replace(
        example,
        features={"target_value": 0.65},
    )

    with pytest.raises(ValueError):
        collect_feature_columns([example])


def test_export_creates_files(tmp_path):

    result = split_dataset()

    output = tmp_path / "dataset"

    manifest = DatasetExporter().export(
        result,
        output,
        data_purpose="DEVELOPMENT_TEST",
    )

    assert manifest.is_file()

    expected_files = {
        "train.csv",
        "validation.csv",
        "test.csv",
        "feature_schema.json",
        "purged_examples.json",
        "manifest.json",
    }

    assert {path.name for path in output.iterdir()} == expected_files


def test_export_partition_row_counts(tmp_path):

    result = split_dataset()

    output = tmp_path / "dataset"

    DatasetExporter().export(
        result,
        output,
        data_purpose="DEVELOPMENT_TEST",
    )

    with (output / "train.csv").open(encoding="utf-8") as file:
        rows = list(csv.DictReader(file))

    assert len(rows) == 14


def test_export_missing_value(tmp_path):

    result = split_dataset()

    output = tmp_path / "dataset"

    DatasetExporter().export(
        result,
        output,
        data_purpose="DEVELOPMENT_TEST",
    )

    with (output / "train.csv").open(encoding="utf-8") as file:
        row = next(csv.DictReader(file))

    assert row["sensor__optional_feature"] == ""


def test_export_manifest_checksums(tmp_path):

    output = tmp_path / "dataset"

    manifest_path = DatasetExporter().export(
        split_dataset(),
        output,
        data_purpose="DEVELOPMENT_TEST",
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    for filename, metadata in manifest["files"].items():
        assert metadata["sha256"] == sha256_file(output / filename)


def test_export_requires_empty_directory(
    tmp_path,
):

    output = tmp_path / "dataset"

    exporter = DatasetExporter()

    exporter.export(
        split_dataset(),
        output,
        data_purpose="DEVELOPMENT_TEST",
    )

    with pytest.raises(FileExistsError):
        exporter.export(
            split_dataset(),
            output,
            data_purpose="DEVELOPMENT_TEST",
        )


def test_export_unapproved_by_default(
    tmp_path,
):

    manifest_path = DatasetExporter().export(
        split_dataset(),
        tmp_path / "dataset",
        data_purpose="DEVELOPMENT_TEST",
    )

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["production_approval"] is False

    assert manifest["data_purpose"] == "DEVELOPMENT_TEST"


def test_export_rejects_invalid_purpose(
    tmp_path,
):

    with pytest.raises(ValueError):
        DatasetExporter().export(
            split_dataset(),
            tmp_path / "dataset",
            data_purpose="UNKNOWN",
        )


def test_evaluation_only_feature_rejected(
    tmp_path,
):

    examples = [make_example(index) for index in range(20)]

    features = dict(examples[-1].features)

    features["unexpected_feature"] = 1.0

    examples[-1] = replace(
        examples[-1],
        features=features,
    )

    result = split_dataset(examples)

    with pytest.raises(ValueError):
        DatasetExporter().export(
            result,
            tmp_path / "dataset",
            data_purpose="DEVELOPMENT_TEST",
        )
