"""Tests for verified GeoNex C3 dataset loading."""

import json
from dataclasses import replace

import pytest

from components.c3_forecasting.dataset_exporter import (
    DatasetExporter,
    sha256_file,
    write_json,
)
from components.c3_forecasting.dataset_loader import (
    DatasetIntegrityError,
    DatasetLoader,
    parse_event_ids,
    parse_feature,
)
from components.c3_forecasting.dataset_splitter import (
    ChronologicalDatasetSplitter,
)
from components.c3_forecasting.ml_demo_data import (
    generate_demo_dataset,
)


@pytest.fixture
def exported_dataset(tmp_path):

    dataset = generate_demo_dataset(
        number_of_origins=120,
        random_seed=42,
    )

    split = ChronologicalDatasetSplitter().split(dataset)

    directory = tmp_path / "dataset"

    manifest = DatasetExporter().export(
        split,
        directory,
        data_purpose="DEVELOPMENT_TEST",
    )

    return (
        directory,
        sha256_file(manifest),
        split,
    )


def load_dataset(exported_dataset):

    directory, digest, _ = exported_dataset

    return DatasetLoader().load(
        directory,
        expected_manifest_sha256=digest,
    )


def update_manifest(
    directory,
    filename,
):
    """Refresh hashes for semantic validation tests."""

    manifest_path = directory / "manifest.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    manifest["files"][filename]["sha256"] = sha256_file(directory / filename)

    write_json(
        manifest_path,
        manifest,
    )

    return sha256_file(manifest_path)


def test_dataset_loaded(exported_dataset):

    loaded = load_dataset(exported_dataset)

    assert loaded.split.total_retained == 120

    assert loaded.data_purpose == ("DEVELOPMENT_TEST")


def test_partition_counts(exported_dataset):

    loaded = load_dataset(exported_dataset)

    assert loaded.split.train.total_examples == 84

    assert loaded.split.validation.total_examples == 18

    assert loaded.split.test.total_examples == 18


def test_examples_preserved(exported_dataset):

    loaded = load_dataset(exported_dataset)

    _, _, original = exported_dataset

    assert loaded.split.train.examples == original.train.examples

    assert loaded.split.validation.examples == original.validation.examples

    assert loaded.split.test.examples == original.test.examples


def test_missing_values_preserved(
    exported_dataset,
):

    loaded = load_dataset(exported_dataset)

    example = loaded.split.train.examples[0]

    assert example.features["sensor__always_missing"] is None


def test_feature_schema_preserved(
    exported_dataset,
):

    loaded = load_dataset(exported_dataset)

    assert len(loaded.feature_columns) == 15

    assert "horizon_seconds" in loaded.feature_columns


def test_manifest_hash_mismatch(
    exported_dataset,
):

    directory, _, _ = exported_dataset

    with pytest.raises(DatasetIntegrityError):
        DatasetLoader().load(
            directory,
            expected_manifest_sha256="0" * 64,
        )


def test_modified_csv_rejected(
    exported_dataset,
):

    directory, digest, _ = exported_dataset

    with (directory / "train.csv").open(
        "a",
        encoding="utf-8",
    ) as file:
        file.write("modified\n")

    with pytest.raises(DatasetIntegrityError):
        DatasetLoader().load(
            directory,
            expected_manifest_sha256=digest,
        )


def test_missing_file_rejected(
    exported_dataset,
):

    directory, digest, _ = exported_dataset

    (directory / "test.csv").unlink()

    with pytest.raises(DatasetIntegrityError):
        DatasetLoader().load(
            directory,
            expected_manifest_sha256=digest,
        )


def test_invalid_header_rejected(
    exported_dataset,
):

    directory, _, _ = exported_dataset

    path = directory / "train.csv"

    lines = path.read_text(encoding="utf-8").splitlines()

    lines[0] = lines[0].replace(
        "target_value",
        "invalid_target",
        1,
    )

    path.write_text(
        "\n".join(lines) + "\n",
        encoding="utf-8",
    )

    digest = update_manifest(
        directory,
        "train.csv",
    )

    with pytest.raises(
        DatasetIntegrityError,
        match="CSV header mismatch",
    ):
        DatasetLoader().load(
            directory,
            expected_manifest_sha256=digest,
        )


def test_row_limit(exported_dataset):

    directory, digest, _ = exported_dataset

    with pytest.raises(DatasetIntegrityError):
        DatasetLoader(maximum_rows_per_partition=10).load(
            directory,
            expected_manifest_sha256=digest,
        )


def test_empty_feature():

    assert parse_feature("") is None


def test_zero_feature():

    assert parse_feature("0") == 0.0


@pytest.mark.parametrize(
    "value",
    [
        "nan",
        "inf",
        "-inf",
    ],
)
def test_non_finite_feature_rejected(value):

    with pytest.raises(DatasetIntegrityError):
        parse_feature(value)


def test_invalid_evidence_ids():

    with pytest.raises(DatasetIntegrityError):
        parse_event_ids('["EVIDENCE-1", "EVIDENCE-1"]')


def test_summary(exported_dataset):

    loaded = load_dataset(exported_dataset)

    summary = loaded.summary()

    assert summary["retained_examples"] == 120

    assert summary["original_purged_examples"] == 0

    assert summary["production_approval"] is False


def test_purge_audit_preserved(tmp_path):

    dataset = generate_demo_dataset(
        number_of_origins=120,
        random_seed=42,
    )

    examples = list(dataset.examples)

    # Remove one otherwise valid example from the
    # retained training set for purge-audit testing.

    original = ChronologicalDatasetSplitter().split(dataset)

    removed = original.train.examples[-1]

    split = replace(
        original,
        train=replace(
            original.train,
            examples=tuple(example for example in original.train.examples if example != removed),
        ),
        purged_examples=(removed,),
        purge_reasons={"development_audit_test": 1},
    )

    assert len(examples) == 120

    directory = tmp_path / "purged_dataset"

    manifest = DatasetExporter().export(
        split,
        directory,
        data_purpose="DEVELOPMENT_TEST",
    )

    loaded = DatasetLoader().load(
        directory,
        expected_manifest_sha256=(sha256_file(manifest)),
    )

    assert loaded.original_example_count == 120

    assert loaded.original_purged_count == 1

    assert loaded.split.total_retained == 119

    assert len(loaded.purge_audit["examples"]) == 1


def test_partition_boundary_validation(
    exported_dataset,
):

    loaded = load_dataset(exported_dataset)

    modified = replace(
        loaded.split,
        test=replace(
            loaded.split.test,
            examples=(loaded.split.train.examples[0],),
        ),
    )

    with pytest.raises(DatasetIntegrityError):
        DatasetLoader._validate_partitions(modified)
