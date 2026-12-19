"""Tests for loading multivariate environmental research datasets."""

import gzip
import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    build_persistence_predictions,
    extract_feature_names,
    load_environmental_dataset,
    normalize_feature_value,
)
from components.c3_forecasting.environmental_dataset_splitter import (
    file_sha256,
    split_environmental_dataset,
)
from components.c3_forecasting.environmental_split_config import (
    EnvironmentalSplitConfig,
)

START = datetime(
    2021,
    1,
    1,
    tzinfo=UTC,
)

SENSOR = "HH-SM-01"
ZONE = "HH-LOCATION-01"

FEATURE_NAMES = (
    f"sensor::{ZONE}::{SENSOR}::latest_value",
    f"sensor::{ZONE}::{SENSOR}::current_usable",
    "group::usable_sensor_fraction",
)


def write_json(path, data):
    path.write_text(
        json.dumps(
            data,
            indent=4,
        ),
        encoding="utf-8",
    )


def write_jsonl(path, records):
    with gzip.open(
        path,
        "wt",
        encoding="utf-8",
    ) as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")


@pytest.fixture
def group():
    return EnvironmentalGroup(
        sensor_instance_id=SENSOR,
        zone_id=ZONE,
        family="soil_moisture",
        canonical_unit="fraction",
        horizon_seconds=3600,
    )


@pytest.fixture
def research_files(tmp_path):

    dataset_directory = tmp_path / "features"

    target_directory = tmp_path / "targets"

    dataset_directory.mkdir()
    target_directory.mkdir()

    feature_path = dataset_directory / "feature_rows.jsonl.gz"

    target_path = target_directory / "environmental_targets.jsonl.gz"

    features = []
    targets = []

    for index in range(10):
        origin = START + timedelta(hours=index)

        target_at = origin + timedelta(hours=1)

        row_id = f"row-{index}"

        latest_value = index / 10
        current_usable = 1

        if index == 1:
            current_usable = 0

        if index == 4:
            latest_value = 0.0

        features.append(
            {
                "row_id": row_id,
                "group_id": "HH-SITE-RESEARCH",
                "forecast_origin": origin.isoformat(),
                "history_start": START.isoformat(),
                "feature_values": [
                    latest_value,
                    current_usable,
                    None,
                ],
            }
        )

        status = "MISSING" if index == 2 else "AVAILABLE"

        targets.append(
            {
                "row_id": row_id,
                "group_id": "HH-SITE-RESEARCH",
                "sensor_instance_id": SENSOR,
                "zone_id": ZONE,
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "horizon_seconds": 3600,
                "forecast_origin": origin.isoformat(),
                "target_at": target_at.isoformat(),
                "target_kind": "FUTURE_SENSOR_VALUE",
                "target_status": status,
                "actual_value": (None if status == "MISSING" else 0.3 + index / 100),
                "actual_observation_id": (f"actual-{index}"),
                "actual_observed_at": target_at.isoformat(),
                "actual_assumed_available_at": target_at.isoformat(),
                "alignment_error_seconds": 0.0,
                "measurement_semantics_verified": False,
                "landslide_event_label": None,
                "production_approval": False,
            }
        )

    write_jsonl(
        feature_path,
        features,
    )

    write_jsonl(
        target_path,
        targets,
    )

    shared = {
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "group_id": "HH-SITE-RESEARCH",
        "source_file_sha256": {"moisture": "a" * 64},
        "configuration_identity": {"version": "test"},
    }

    feature_manifest = {
        **shared,
        "dataset_sha256": "b" * 64,
        "row_count": 10,
        "feature_count": 3,
        "feature_schema": list(FEATURE_NAMES),
        "feature_file": feature_path.name,
        "future_targets_included": False,
        "landslide_labels_included": False,
        "files": {
            feature_path.name: {"sha256": file_sha256(feature_path)},
        },
    }

    target_manifest = {
        **shared,
        "parent_dataset_sha256": "b" * 64,
        "parent_row_count": 10,
        "completed_rows": 10,
        "target_alignment_policy": "EXACT",
        "landslide_event_labels_included": False,
        "target_file": target_path.name,
        "target_file_sha256": file_sha256(target_path),
        "label_cutoff": (START + timedelta(days=20)).isoformat(),
        "candidate_horizons_seconds": [3600],
        "target_sensor_count": 1,
        "target_group_count": 1,
        "potential_targets": 10,
        "total_targets": 10,
        "available_targets": 9,
        "unavailable_targets": 1,
        "status_counts": {
            "AVAILABLE": 9,
            "MISSING": 1,
        },
        "groups": [
            {
                "sensor_instance_id": SENSOR,
                "horizon_seconds": 3600,
            }
        ],
    }

    write_json(
        dataset_directory / "dataset_manifest.json",
        feature_manifest,
    )

    write_json(
        target_directory / "target_manifest.json",
        target_manifest,
    )

    split_directory = split_environmental_dataset(
        dataset_directory=dataset_directory,
        target_directory=target_directory,
        output_root=tmp_path / "splits",
        config=EnvironmentalSplitConfig(minimum_origins_per_partition=1),
    )

    return {
        "dataset_directory": dataset_directory,
        "target_directory": target_directory,
        "split_directory": split_directory,
        "feature_path": feature_path,
        "split_path": (split_directory / "split_targets.jsonl.gz"),
        "features": features,
    }


@pytest.fixture
def dataset(research_files):
    return load_environmental_dataset(
        dataset_directory=research_files["dataset_directory"],
        split_directory=research_files["split_directory"],
    )


def get_partition(dataset, partition):
    return dataset.get_partition(
        sensor_instance_id=SENSOR,
        horizon_seconds=3600,
        partition=partition,
    )


def test_string_feature_schema():
    result = extract_feature_names(["feature_a", "feature_b"])

    assert result == (
        "feature_a",
        "feature_b",
    )


def test_object_feature_schema():
    result = extract_feature_names(
        [
            {"name": "feature_a"},
            {"feature_name": "feature_b"},
        ]
    )

    assert result == (
        "feature_a",
        "feature_b",
    )


def test_duplicate_feature_names():
    with pytest.raises(ValueError):
        extract_feature_names(["feature_a", "feature_a"])


def test_empty_feature_schema():
    with pytest.raises(ValueError):
        extract_feature_names([])


def test_invalid_feature_schema():
    with pytest.raises(ValueError):
        extract_feature_names([None])


def test_conflicting_feature_schema_names():
    with pytest.raises(ValueError):
        extract_feature_names(
            [
                {
                    "name": "feature_a",
                    "feature_name": "feature_b",
                }
            ]
        )


def test_missing_value_preserved():
    assert np.isnan(normalize_feature_value(None))


def test_zero_value_preserved():
    assert normalize_feature_value(0) == 0.0


def test_boolean_features():
    assert normalize_feature_value(True) == 1.0

    assert normalize_feature_value(False) == 0.0


@pytest.mark.parametrize(
    "value",
    [
        float("nan"),
        float("inf"),
        float("-inf"),
        "0.25",
        [],
        {},
    ],
)
def test_invalid_feature_value(value):
    with pytest.raises(ValueError):
        normalize_feature_value(value)


def test_persistence_prediction(group):
    X = np.asarray(
        [
            [0.4, 1.0, 1.0],
            [0.2, 1.0, 1.0],
        ]
    )

    result = build_persistence_predictions(
        X,
        feature_names=FEATURE_NAMES,
        group=group,
    )

    assert np.allclose(
        result,
        [0.4, 0.2],
    )


def test_unusable_persistence_prediction(group):
    X = np.asarray(
        [
            [0.4, 0.0, 1.0],
        ]
    )

    result = build_persistence_predictions(
        X,
        feature_names=FEATURE_NAMES,
        group=group,
    )

    assert np.isnan(result[0])


def test_missing_persistence_prediction(group):
    X = np.asarray([[np.nan, 1.0, 1.0]])

    result = build_persistence_predictions(
        X,
        feature_names=FEATURE_NAMES,
        group=group,
    )

    assert np.isnan(result[0])


def test_zero_persistence_prediction(group):
    X = np.asarray([[0.0, 1.0, 1.0]])

    result = build_persistence_predictions(
        X,
        feature_names=FEATURE_NAMES,
        group=group,
    )

    assert result[0] == 0.0


def test_missing_persistence_columns(group):
    X = np.asarray([[0.5]])

    with pytest.raises(ValueError):
        build_persistence_predictions(
            X,
            feature_names=("unrelated_feature",),
            group=group,
        )


def test_dataset_dimensions(dataset):
    assert dataset.feature_row_count == 10
    assert dataset.feature_count == 3
    assert dataset.group_count == 1


def test_training_partition(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert partition.sample_count == 4
    assert partition.X.shape == (4, 3)
    assert partition.y.shape == (4,)


def test_validation_partition(dataset):
    partition = get_partition(
        dataset,
        "VALIDATION",
    )

    assert partition.sample_count == 1
    assert partition.X.shape == (1, 3)


def test_feature_and_target_alignment(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert partition.row_ids == (
        "row-0",
        "row-1",
        "row-3",
        "row-4",
    )

    assert np.allclose(
        partition.y,
        [0.30, 0.31, 0.33, 0.34],
    )


def test_chronological_training_order(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert list(partition.forecast_origins) == sorted(partition.forecast_origins)


def test_training_missing_values_preserved(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert np.isnan(partition.X[:, 2]).all()


def test_training_persistence_coverage(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert partition.persistence_available_count == 3

    assert partition.persistence_coverage == pytest.approx(0.75)


def test_training_arrays_are_read_only(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert partition.X.flags.writeable is False
    assert partition.y.flags.writeable is False

    assert partition.persistence_predictions.flags.writeable is False


def test_actual_target_ids_retained(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert partition.actual_observation_ids == (
        "actual-0",
        "actual-1",
        "actual-3",
        "actual-4",
    )


def test_availability_timestamps_retained(dataset):
    partition = get_partition(
        dataset,
        "TRAINING",
    )

    assert partition.actual_available_timestamps == partition.target_timestamps


def test_test_access_disabled_by_default(dataset):
    assert dataset.test_access_enabled is False

    with pytest.raises(PermissionError):
        get_partition(
            dataset,
            "TEST",
        )


def test_explicit_test_access(research_files):
    dataset = load_environmental_dataset(
        dataset_directory=research_files["dataset_directory"],
        split_directory=research_files["split_directory"],
        include_test=True,
    )

    partition = get_partition(
        dataset,
        "TEST",
    )

    assert dataset.test_access_enabled is True
    assert partition.sample_count == 2

    assert partition.row_ids == (
        "row-8",
        "row-9",
    )


def test_unknown_partition(dataset):
    with pytest.raises(ValueError):
        get_partition(
            dataset,
            "UNKNOWN",
        )


def test_unknown_sensor(dataset):
    with pytest.raises(KeyError):
        dataset.get_partition(
            sensor_instance_id="UNKNOWN",
            horizon_seconds=3600,
            partition="TRAINING",
        )


def test_loader_summary(dataset):
    report = dataset.summary()

    assert report["feature_count"] == 3
    assert report["target_group_count"] == 1
    assert report["loaded_examples"] == 5
    assert report["test_access_enabled"] is False
    assert report["production_approval"] is False

    assert report["decision_counts"] == {
        "TRAINING": 4,
        "VALIDATION": 1,
        "TEST": 2,
        "PURGED": 2,
        "UNAVAILABLE": 1,
    }


def test_modified_feature_file_rejected(research_files):
    features = research_files["features"]

    features[0]["feature_values"][0] = 0.99

    write_jsonl(
        research_files["feature_path"],
        features,
    )

    with pytest.raises(
        ValueError,
        match="Checksum mismatch",
    ):
        load_environmental_dataset(
            dataset_directory=research_files["dataset_directory"],
            split_directory=research_files["split_directory"],
        )


def test_modified_split_file_rejected(research_files):
    path = research_files["split_path"]

    with path.open("ab") as handle:
        handle.write(b"modified")

    with pytest.raises(
        ValueError,
        match="Checksum mismatch",
    ):
        load_environmental_dataset(
            dataset_directory=research_files["dataset_directory"],
            split_directory=research_files["split_directory"],
        )


def test_tampered_partition_rejected(research_files):

    split_path = research_files["split_path"]

    with gzip.open(
        split_path,
        "rt",
        encoding="utf-8",
    ) as handle:
        records = [json.loads(line) for line in handle]

    records[0]["split_decision"] = "VALIDATION"

    write_jsonl(
        split_path,
        records,
    )

    manifest_path = research_files["split_directory"] / "split_manifest.json"

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    manifest["split_file_sha256"] = file_sha256(split_path)

    write_json(
        manifest_path,
        manifest,
    )

    with pytest.raises(
        ValueError,
        match="Stored split decision failed verification",
    ):
        load_environmental_dataset(
            dataset_directory=research_files["dataset_directory"],
            split_directory=research_files["split_directory"],
        )
