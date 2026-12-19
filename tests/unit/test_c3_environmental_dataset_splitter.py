"""Tests for leakage-aware environmental dataset splitting."""

import gzip
import json
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.environmental_dataset_splitter import (
    assign_target,
    build_split_boundaries,
    file_sha256,
    load_feature_origins,
    parse_timestamp,
    split_environmental_dataset,
    validate_checksum,
    validate_parent_manifests,
)
from components.c3_forecasting.environmental_split_config import (
    EnvironmentalSplitConfig,
    load_environmental_split_config,
)

START = datetime(
    2021,
    1,
    1,
    tzinfo=UTC,
)


@pytest.fixture
def config():
    return EnvironmentalSplitConfig(minimum_origins_per_partition=1)


@pytest.fixture
def origins():
    return [START + timedelta(hours=index) for index in range(100)]


@pytest.fixture
def boundaries(origins, config):
    return build_split_boundaries(
        origins,
        config,
    )


def make_target(
    origin,
    *,
    horizon=3600,
    value=0.25,
    delay_seconds=0,
    status="AVAILABLE",
):
    target_at = origin + timedelta(seconds=horizon)

    available_at = target_at + timedelta(seconds=delay_seconds)

    return {
        "row_id": f"row-{origin.isoformat()}",
        "group_id": "HH-SITE-RESEARCH",
        "sensor_instance_id": "HH-SM-01",
        "zone_id": "HH-LOCATION-01",
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "forecast_origin": origin.isoformat(),
        "horizon_seconds": horizon,
        "target_at": target_at.isoformat(),
        "target_status": status,
        "target_kind": "FUTURE_SENSOR_VALUE",
        "actual_observation_id": (f"actual-{target_at.isoformat()}"),
        "actual_observed_at": target_at.isoformat(),
        "actual_assumed_available_at": available_at.isoformat(),
        "actual_value": value,
        "alignment_error_seconds": 0.0,
        "landslide_event_label": None,
        "measurement_semantics_verified": False,
        "production_approval": False,
    }


def make_decision(target, boundaries):
    return assign_target(
        target,
        boundaries=boundaries,
        label_cutoff=START + timedelta(days=20),
    )


def test_default_configuration():
    config = load_environmental_split_config()

    assert config.training_percent == 60
    assert config.validation_percent == 20
    assert config.test_percent == 20


def test_custom_configuration():
    config = EnvironmentalSplitConfig(
        training_percent=70,
        validation_percent=15,
        test_percent=15,
    )

    assert config.training_percent == 70


def test_invalid_percentage_total():
    with pytest.raises(ValueError):
        EnvironmentalSplitConfig(
            training_percent=70,
            validation_percent=20,
            test_percent=20,
        )


@pytest.mark.parametrize(
    "percentage",
    [0, -1, True, 10.5, 100],
)
def test_invalid_percentage(percentage):
    with pytest.raises(ValueError):
        EnvironmentalSplitConfig(training_percent=percentage)


def test_boundary_purging_cannot_be_disabled():
    with pytest.raises(ValueError):
        EnvironmentalSplitConfig(purge_boundary_targets=False)


def test_late_purging_cannot_be_disabled():
    with pytest.raises(ValueError):
        EnvironmentalSplitConfig(purge_late_availability=False)


def test_minimum_origins_validation():
    with pytest.raises(ValueError):
        EnvironmentalSplitConfig(minimum_origins_per_partition=0)


def test_chronological_boundaries(boundaries):
    assert boundaries.training_origins == 60
    assert boundaries.validation_origins == 20
    assert boundaries.test_origins == 20

    assert boundaries.validation_start == (START + timedelta(hours=60))

    assert boundaries.test_start == (START + timedelta(hours=80))


def test_unsorted_origins(origins, config):
    boundaries = build_split_boundaries(
        list(reversed(origins)),
        config,
    )

    assert boundaries.first_origin == START
    assert boundaries.training_origins == 60


def test_duplicate_origins(origins, config):
    boundaries = build_split_boundaries(
        origins + origins,
        config,
    )

    assert boundaries.training_origins == 60
    assert boundaries.validation_origins == 20
    assert boundaries.test_origins == 20


def test_empty_origins(config):
    with pytest.raises(ValueError):
        build_split_boundaries([], config)


def test_insufficient_origins():
    config = EnvironmentalSplitConfig(minimum_origins_per_partition=20)

    with pytest.raises(ValueError):
        build_split_boundaries(
            [START + timedelta(hours=index) for index in range(10)],
            config,
        )


def test_timezone_required():
    with pytest.raises(ValueError):
        parse_timestamp("2021-01-01T00:00:00")


def test_timezone_conversion():
    result = parse_timestamp("2021-01-01T05:30:00+05:30")

    assert result == START


def test_training_target(boundaries):
    result = make_decision(
        make_target(START + timedelta(hours=10)),
        boundaries,
    )

    assert result.decision == "TRAINING"
    assert result.reason is None


def test_validation_target(boundaries):
    result = make_decision(
        make_target(START + timedelta(hours=65)),
        boundaries,
    )

    assert result.decision == "VALIDATION"


def test_test_target(boundaries):
    result = make_decision(
        make_target(START + timedelta(hours=90)),
        boundaries,
    )

    assert result.decision == "TEST"


def test_training_boundary_target_purged(boundaries):
    result = make_decision(
        make_target(START + timedelta(hours=59)),
        boundaries,
    )

    assert result.decision == "PURGED"

    assert result.reason == ("TARGET_CROSSES_PARTITION_BOUNDARY")


def test_validation_boundary_target_purged(boundaries):
    result = make_decision(
        make_target(START + timedelta(hours=79)),
        boundaries,
    )

    assert result.origin_partition == "VALIDATION"
    assert result.decision == "PURGED"


def test_long_horizon_target_purged(boundaries):
    result = make_decision(
        make_target(
            START + timedelta(hours=50),
            horizon=86400,
        ),
        boundaries,
    )

    assert result.decision == "PURGED"


def test_short_horizon_target_preserved(boundaries):
    result = make_decision(
        make_target(
            START + timedelta(hours=50),
            horizon=1800,
        ),
        boundaries,
    )

    assert result.decision == "TRAINING"


def test_late_target_availability_purged(boundaries):
    result = make_decision(
        make_target(
            START + timedelta(hours=58),
            delay_seconds=3600,
        ),
        boundaries,
    )

    assert result.decision == "PURGED"

    assert result.reason == ("TARGET_AVAILABLE_AFTER_PARTITION_BOUNDARY")


@pytest.mark.parametrize(
    "status",
    [
        "PENDING",
        "MISSING",
        "UNAVAILABLE",
        "AMBIGUOUS",
        "OUTSIDE_SOURCE_SPAN",
        "NOT_AVAILABLE_AS_OF",
    ],
)
def test_unavailable_target(boundaries, status):
    result = make_decision(
        make_target(
            START,
            status=status,
            value=None,
        ),
        boundaries,
    )

    assert result.decision == "UNAVAILABLE"
    assert result.reason == status


def test_zero_target_value_preserved(boundaries):
    result = make_decision(
        make_target(
            START,
            value=0.0,
        ),
        boundaries,
    )

    assert result.decision == "TRAINING"


@pytest.mark.parametrize(
    "value",
    [
        None,
        True,
        float("nan"),
        float("inf"),
        "0.25",
    ],
)
def test_invalid_available_value(boundaries, value):
    with pytest.raises(ValueError):
        make_decision(
            make_target(
                START,
                value=value,
            ),
            boundaries,
        )


def test_incorrect_target_timestamp(boundaries):
    target = make_target(START)

    target["target_at"] = (START + timedelta(hours=2)).isoformat()

    with pytest.raises(ValueError):
        make_decision(target, boundaries)


def test_incorrect_actual_timestamp(boundaries):
    target = make_target(START)

    target["actual_observed_at"] = (START + timedelta(hours=2)).isoformat()

    with pytest.raises(ValueError):
        make_decision(target, boundaries)


def test_invalid_availability_timestamp(boundaries):
    target = make_target(START)

    target["actual_assumed_available_at"] = START.isoformat()

    with pytest.raises(ValueError):
        make_decision(target, boundaries)


def test_future_target_after_label_cutoff(boundaries):
    target = make_target(START)

    with pytest.raises(ValueError):
        assign_target(
            target,
            boundaries=boundaries,
            label_cutoff=START,
        )


def test_actual_observation_identity_required(boundaries):
    target = make_target(START)

    target["actual_observation_id"] = None

    with pytest.raises(ValueError):
        make_decision(target, boundaries)


def test_production_approved_target_rejected(boundaries):
    target = make_target(START)

    target["production_approval"] = True

    with pytest.raises(ValueError):
        make_decision(target, boundaries)


def test_landslide_label_rejected(boundaries):
    target = make_target(START)

    target["landslide_event_label"] = 1

    with pytest.raises(ValueError):
        make_decision(target, boundaries)


def test_checksum_validation(tmp_path):
    path = tmp_path / "data.txt"

    path.write_text(
        "original",
        encoding="utf-8",
    )

    checksum = file_sha256(path)

    validate_checksum(path, checksum)

    path.write_text(
        "modified",
        encoding="utf-8",
    )

    with pytest.raises(ValueError):
        validate_checksum(path, checksum)


def write_jsonl(path, records):
    with gzip.open(
        path,
        "wt",
        encoding="utf-8",
    ) as handle:
        for record in records:
            handle.write(json.dumps(record) + "\n")


def write_json(path, data):
    path.write_text(
        json.dumps(data, indent=4),
        encoding="utf-8",
    )


@pytest.fixture
def research_dataset(tmp_path):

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

        row_id = f"row-{origin.isoformat()}"

        features.append(
            {
                "row_id": row_id,
                "group_id": "HH-SITE-RESEARCH",
                "forecast_origin": origin.isoformat(),
                "history_start": START.isoformat(),
                "feature_values": [
                    0.25,
                    None,
                ],
            }
        )

        target = make_target(origin)

        if index == 2:
            target["target_status"] = "MISSING"
            target["actual_value"] = None

        targets.append(target)

    write_jsonl(feature_path, features)
    write_jsonl(target_path, targets)

    shared = {
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "group_id": "HH-SITE-RESEARCH",
        "configuration_identity": {"version": "test"},
        "source_file_sha256": {"moisture": "a" * 64},
    }

    feature_manifest = {
        **shared,
        "dataset_sha256": "b" * 64,
        "row_count": 10,
        "feature_count": 2,
        "feature_schema": ["feature_a", "feature_b"],
        "future_targets_included": False,
        "landslide_labels_included": False,
        "feature_file": feature_path.name,
        "files": {feature_path.name: {"sha256": file_sha256(feature_path)}},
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
        "total_targets": 10,
        "potential_targets": 10,
        "available_targets": 9,
        "unavailable_targets": 1,
        "status_counts": {
            "AVAILABLE": 9,
            "MISSING": 1,
        },
        "groups": [
            {
                "sensor_instance_id": "HH-SM-01",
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

    return {
        "dataset_directory": dataset_directory,
        "target_directory": target_directory,
        "feature_path": feature_path,
        "target_path": target_path,
        "feature_manifest": feature_manifest,
        "target_manifest": target_manifest,
        "features": features,
        "targets": targets,
    }


def test_parent_manifest_identity(research_dataset):
    validate_parent_manifests(
        research_dataset["feature_manifest"],
        research_dataset["target_manifest"],
    )


def test_parent_identity_mismatch(research_dataset):
    target_manifest = research_dataset["target_manifest"]

    target_manifest["parent_dataset_sha256"] = "c" * 64

    with pytest.raises(ValueError):
        validate_parent_manifests(
            research_dataset["feature_manifest"],
            target_manifest,
        )


def test_incomplete_parent_rejected(research_dataset):
    feature_manifest = research_dataset["feature_manifest"]

    feature_manifest["status"] = "INCOMPLETE"

    with pytest.raises(ValueError):
        validate_parent_manifests(
            feature_manifest,
            research_dataset["target_manifest"],
        )


def test_feature_rows_loaded(research_dataset):
    origins = load_feature_origins(
        research_dataset["feature_path"],
        manifest=research_dataset["feature_manifest"],
    )

    assert len(origins) == 10


def test_feature_vector_mismatch(research_dataset):
    features = research_dataset["features"]

    features[0]["feature_values"] = [0.25]

    write_jsonl(
        research_dataset["feature_path"],
        features,
    )

    with pytest.raises(ValueError):
        load_feature_origins(
            research_dataset["feature_path"],
            manifest=research_dataset["feature_manifest"],
        )


def test_duplicate_feature_identity(research_dataset):
    features = research_dataset["features"]

    features.append(features[0])

    write_jsonl(
        research_dataset["feature_path"],
        features,
    )

    with pytest.raises(ValueError):
        load_feature_origins(
            research_dataset["feature_path"],
            manifest=research_dataset["feature_manifest"],
        )


def test_end_to_end_split(
    research_dataset,
    tmp_path,
    config,
):
    result = split_environmental_dataset(
        dataset_directory=research_dataset["dataset_directory"],
        target_directory=research_dataset["target_directory"],
        output_root=tmp_path / "output",
        config=config,
    )

    manifest = json.loads((result / "split_manifest.json").read_text(encoding="utf-8"))

    assert manifest["status"] == "COMPLETED"
    assert manifest["total_targets"] == 10

    assert manifest["decision_counts"] == {
        "TRAINING": 4,
        "VALIDATION": 1,
        "TEST": 2,
        "PURGED": 2,
        "UNAVAILABLE": 1,
    }

    assert manifest["eligible_examples"] == 7
    assert manifest["production_approval"] is False
    assert manifest["model_training_authorized"] is False

    assert (result / "split_targets.jsonl.gz").exists()

    validate_checksum(
        result / manifest["split_file"],
        manifest["split_file_sha256"],
    )


def test_duplicate_target_rejected(
    research_dataset,
    tmp_path,
    config,
):
    targets = research_dataset["targets"]

    targets[-1] = targets[0]

    target_path = research_dataset["target_path"]

    write_jsonl(
        target_path,
        targets,
    )

    target_manifest = research_dataset["target_manifest"]

    target_manifest["target_file_sha256"] = file_sha256(target_path)

    write_json(
        research_dataset["target_directory"] / "target_manifest.json",
        target_manifest,
    )

    output_root = tmp_path / "output"

    with pytest.raises(
        ValueError,
        match="Duplicate environmental target",
    ):
        split_environmental_dataset(
            dataset_directory=research_dataset["dataset_directory"],
            target_directory=research_dataset["target_directory"],
            output_root=output_root,
            config=config,
        )

    assert not list(output_root.iterdir())


def test_modified_feature_file_rejected(
    research_dataset,
    tmp_path,
    config,
):
    features = research_dataset["features"]

    features[0]["feature_values"][0] = 0.99

    write_jsonl(
        research_dataset["feature_path"],
        features,
    )

    with pytest.raises(
        ValueError,
        match="Checksum mismatch",
    ):
        split_environmental_dataset(
            dataset_directory=research_dataset["dataset_directory"],
            target_directory=research_dataset["target_directory"],
            output_root=tmp_path / "output",
            config=config,
        )
