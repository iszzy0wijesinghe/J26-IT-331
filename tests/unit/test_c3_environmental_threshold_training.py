"""Tests for real-data environmental threshold training."""

import hashlib
import json
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from components.c3_forecasting import (
    environmental_threshold_training as training_module,
)
from components.c3_forecasting.adaptive_environmental_thresholds import (
    AdaptiveThresholdConfig,
    build_threshold_report,
)
from components.c3_forecasting.environmental_dataset_loader import (
    EnvironmentalGroup,
    EnvironmentalPartition,
)
from components.c3_forecasting.environmental_threshold_training import (
    build_training_target_index,
    match_original_target,
    partition_training_records,
    recover_training_observations,
    train_environmental_thresholds,
    validate_split_manifest,
    verify_target_file,
)

SOURCE_ID = "HH-SITE-RESEARCH"

BOUNDARY = datetime(
    2021,
    9,
    19,
    4,
    30,
    tzinfo=UTC,
)

ORIGIN = BOUNDARY - timedelta(hours=2)

TARGET = ORIGIN + timedelta(minutes=30)

OBSERVED = TARGET + timedelta(minutes=2)

AVAILABLE = OBSERVED + timedelta(minutes=1)


def make_group(
    horizon=1800,
    sensor="HH-SM-01",
):
    """Build a real loader group structure."""

    return EnvironmentalGroup(
        sensor_instance_id=sensor,
        zone_id="HH-LOCATION-01",
        family="soil_moisture",
        canonical_unit="fraction",
        horizon_seconds=horizon,
    )


def make_partition(
    *,
    group=None,
    partition="TRAINING",
    origin=ORIGIN,
    target=None,
    available=AVAILABLE,
    observation_id="observation-001",
    row_id="row-001",
    value=0.35,
):
    """Build a model-ready training partition."""

    if group is None:
        group = make_group()

    if target is None:
        target = origin + timedelta(seconds=group.horizon_seconds)

    return EnvironmentalPartition(
        group=group,
        partition=partition,
        feature_names=("test_feature",),
        X=np.array(
            [[1.0]],
            dtype=float,
        ),
        y=np.array(
            [value],
            dtype=float,
        ),
        persistence_predictions=np.array(
            [0.34],
            dtype=float,
        ),
        row_ids=(row_id,),
        forecast_origins=(origin,),
        target_timestamps=(target,),
        actual_available_timestamps=(available,),
        actual_observation_ids=(observation_id,),
    )


def make_training_record(
    partition=None,
):
    """Materialize one indexed training target."""

    if partition is None:
        partition = make_partition()

    return next(
        partition_training_records(
            partition,
            training_boundary=BOUNDARY,
        )
    )


def make_original_record(
    training=None,
    observed_at=OBSERVED,
):
    """Create the original environmental target representation."""

    if training is None:
        _, training = make_training_record()

    return {
        "row_id": training["row_id"],
        "group_id": SOURCE_ID,
        "zone_id": training["zone_id"],
        "sensor_instance_id": training["sensor_instance_id"],
        "family": training["family"],
        "canonical_unit": training["canonical_unit"],
        "horizon_seconds": training["horizon_seconds"],
        "target_kind": "FUTURE_SENSOR_VALUE",
        "target_status": "AVAILABLE",
        "forecast_origin": training["forecast_origin"].isoformat(),
        "target_at": training["target_at"].isoformat(),
        "actual_observed_at": (observed_at.isoformat()),
        "actual_assumed_available_at": training["actual_available_at"].isoformat(),
        "actual_observation_id": training["actual_observation_id"],
        "actual_value": training["actual_value"],
        "landslide_event_label": None,
        "measurement_semantics_verified": False,
        "production_approval": False,
    }


def match(
    original=None,
    training=None,
):
    """Match original evidence to the training target."""

    if training is None:
        _, training = make_training_record()

    if original is None:
        original = make_original_record(training)

    return match_original_target(
        original,
        training,
        source_id=SOURCE_ID,
        training_boundary=BOUNDARY,
    )


class FakeDataset:
    """Small in-memory dataset for adapter integration tests."""

    def __init__(
        self,
        partitions,
        *,
        dataset_summary=None,
        mapping_groups=False,
    ):
        self.partitions = {partition.group.key: partition for partition in partitions}

        groups = [partition.group for partition in partitions]

        if mapping_groups:
            self.groups = {group.key: group for group in groups}
        else:
            self.groups = tuple(groups)

        self.requests = []

        self.dataset_summary = dataset_summary or {}

    def get_partition(
        self,
        *,
        sensor_instance_id,
        horizon_seconds,
        partition,
    ):
        self.requests.append(partition)

        if partition != "TRAINING":
            raise AssertionError("Non-training partition requested")

        return self.partitions[
            (
                sensor_instance_id,
                horizon_seconds,
            )
        ]

    def summary(self):
        return self.dataset_summary


def test_training_target_extracted():
    key, record = make_training_record()

    assert key == (
        "row-001",
        "HH-SM-01",
        1800,
    )

    assert record["actual_value"] == pytest.approx(0.35)

    assert record["actual_observation_id"] == ("observation-001")


@pytest.mark.parametrize(
    "partition",
    [
        "VALIDATION",
        "TEST",
    ],
)
def test_non_training_partition_rejected(
    partition,
):
    with pytest.raises(
        ValueError,
        match="Only the TRAINING",
    ):
        list(
            partition_training_records(
                make_partition(partition=partition),
                training_boundary=BOUNDARY,
            )
        )


def test_training_boundary_enforced():
    partition = make_partition(available=BOUNDARY)

    with pytest.raises(
        ValueError,
        match="crosses validation boundary",
    ):
        list(
            partition_training_records(
                partition,
                training_boundary=BOUNDARY,
            )
        )


def test_training_horizon_mismatch():
    partition = make_partition(target=ORIGIN + timedelta(hours=1))

    with pytest.raises(
        ValueError,
        match="horizon mismatch",
    ):
        list(
            partition_training_records(
                partition,
                training_boundary=BOUNDARY,
            )
        )


def test_training_index_uses_training_only():
    dataset = FakeDataset([make_partition()])

    index = build_training_target_index(
        dataset,
        training_boundary=BOUNDARY,
    )

    assert len(index) == 1

    assert dataset.requests == ["TRAINING"]


def test_mapping_group_collection():
    dataset = FakeDataset(
        [make_partition()],
        mapping_groups=True,
    )

    index = build_training_target_index(
        dataset,
        training_boundary=BOUNDARY,
    )

    assert len(index) == 1


def test_original_observation_timestamp_preserved():
    record = match()

    assert record["observed_at"] == (OBSERVED.isoformat())

    assert record["observed_at"] != (TARGET.isoformat())

    assert record["available_at"] == (AVAILABLE.isoformat())


def test_research_provenance_preserved():
    record = match()

    assert record["source_id"] == SOURCE_ID

    assert record["partition"] == "TRAIN"

    assert record["data_purpose"] == "RESEARCH"

    assert record["measurement_semantics_verified"] is False


def test_original_target_value_preserved():
    record = match()

    assert record["value"] == pytest.approx(0.35)


def test_unavailable_original_target_rejected():
    original = make_original_record()

    original["target_status"] = "MISSING"

    with pytest.raises(
        ValueError,
        match="not available",
    ):
        match(original)


def test_wrong_target_kind_rejected():
    original = make_original_record()

    original["target_kind"] = "LANDSLIDE_EVENT"

    with pytest.raises(
        ValueError,
        match="Unsupported training target kind",
    ):
        match(original)


def test_wrong_research_source_rejected():
    original = make_original_record()

    original["group_id"] = "OTHER-SITE"

    with pytest.raises(
        ValueError,
        match="research source mismatch",
    ):
        match(original)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("row_id", "wrong-row"),
        (
            "actual_observation_id",
            "wrong-observation",
        ),
        ("sensor_instance_id", "wrong-sensor"),
        ("zone_id", "wrong-zone"),
        ("canonical_unit", "percent"),
        ("family", "temperature"),
        ("horizon_seconds", 3600),
    ],
)
def test_original_identity_mismatch(
    field,
    value,
):
    original = make_original_record()

    original[field] = value

    with pytest.raises(
        ValueError,
        match="identity mismatch",
    ):
        match(original)


def test_modified_target_value_rejected():
    original = make_original_record()

    original["actual_value"] = 0.90

    with pytest.raises(
        ValueError,
        match="target value mismatch",
    ):
        match(original)


def test_modified_forecast_origin_rejected():
    original = make_original_record()

    original["forecast_origin"] = (ORIGIN - timedelta(minutes=1)).isoformat()

    with pytest.raises(
        ValueError,
        match="forecast origin mismatch",
    ):
        match(original)


def test_modified_target_timestamp_rejected():
    original = make_original_record()

    original["target_at"] = (TARGET + timedelta(minutes=1)).isoformat()

    with pytest.raises(
        ValueError,
        match="requested target timestamp mismatch",
    ):
        match(original)


def test_modified_availability_rejected():
    original = make_original_record()

    original["actual_assumed_available_at"] = (AVAILABLE + timedelta(minutes=1)).isoformat()

    with pytest.raises(
        ValueError,
        match="availability timestamp mismatch",
    ):
        match(original)


def test_actual_before_forecast_rejected():
    original = make_original_record(observed_at=ORIGIN)

    with pytest.raises(
        ValueError,
        match="must follow forecast origin",
    ):
        match(original)


def test_actual_after_availability_rejected():
    original = make_original_record(observed_at=(AVAILABLE + timedelta(minutes=1)))

    with pytest.raises(
        ValueError,
        match="availability precedes observation",
    ):
        match(original)


def test_production_approval_rejected():
    original = make_original_record()

    original["production_approval"] = True

    with pytest.raises(
        ValueError,
        match="operational target approval",
    ):
        match(original)


def test_unexpected_landslide_label_rejected():
    original = make_original_record()

    original["landslide_event_label"] = 1

    with pytest.raises(
        ValueError,
        match="Unexpected landslide event label",
    ):
        match(original)


def test_non_training_targets_ignored():
    key, training = make_training_record()

    original = make_original_record(training)

    other_partition_record = {
        "row_id": "non-training-row",
        "sensor_instance_id": "HH-SM-01",
        "horizon_seconds": 1800,
    }

    recovered = list(
        recover_training_observations(
            [
                original,
                other_partition_record,
            ],
            training_index={key: training},
            source_id=SOURCE_ID,
            training_boundary=BOUNDARY,
        )
    )

    assert len(recovered) == 1


def test_missing_original_target_rejected():
    key, training = make_training_record()

    with pytest.raises(
        ValueError,
        match="no original observation",
    ):
        list(
            recover_training_observations(
                [],
                training_index={key: training},
                source_id=SOURCE_ID,
                training_boundary=BOUNDARY,
            )
        )


def test_duplicate_original_target_rejected():
    key, training = make_training_record()

    original = make_original_record(training)

    with pytest.raises(
        ValueError,
        match="Duplicate original training target",
    ):
        list(
            recover_training_observations(
                [
                    original,
                    original,
                ],
                training_index={key: training},
                source_id=SOURCE_ID,
                training_boundary=BOUNDARY,
            )
        )


def test_same_actual_across_horizons_deduplicated():
    first_partition = make_partition()

    second_partition = make_partition(
        group=make_group(horizon=3600),
        origin=(ORIGIN - timedelta(minutes=30)),
        row_id="row-002",
    )

    first_key, first_training = make_training_record(first_partition)

    second_key, second_training = make_training_record(second_partition)

    records = recover_training_observations(
        [
            make_original_record(first_training),
            make_original_record(second_training),
        ],
        training_index={
            first_key: first_training,
            second_key: second_training,
        },
        source_id=SOURCE_ID,
        training_boundary=BOUNDARY,
    )

    config = AdaptiveThresholdConfig(
        minimum_observations=1,
        minimum_observed_days=1,
        minimum_distinct_values=1,
    )

    report = build_threshold_report(
        records,
        as_of=BOUNDARY,
        config=config,
    )

    profile = report["sensors"][0]

    assert profile["reference_observations"] == 1

    assert profile["duplicates_excluded"] == 1


def test_original_target_hash_verified(
    tmp_path,
):
    path = tmp_path / "targets.jsonl"

    path.write_text(
        '{"example": 1}\n',
        encoding="utf-8",
    )

    checksum = hashlib.sha256(path.read_bytes()).hexdigest()

    result = verify_target_file(
        path,
        {"parent_target_file_sha256": (checksum)},
    )

    assert result == checksum


def test_modified_target_file_rejected(
    tmp_path,
):
    path = tmp_path / "targets.jsonl"

    path.write_text(
        "modified evidence",
        encoding="utf-8",
    )

    with pytest.raises(
        ValueError,
        match="target file checksum mismatch",
    ):
        verify_target_file(
            path,
            {"parent_target_file_sha256": ("a" * 64)},
        )


def make_split_manifest(
    target_sha256="a" * 64,
):
    """Create a verified research split manifest."""

    return {
        "split_version": "environmental-split-1.0.0",
        "status": "COMPLETED",
        "data_purpose": "RESEARCH",
        "production_approval": False,
        "group_id": SOURCE_ID,
        "parent_dataset_sha256": "b" * 64,
        "parent_target_file_sha256": target_sha256,
        "boundaries": {
            "validation_start": (BOUNDARY.isoformat()),
        },
        "decision_counts": {
            "TRAINING": 1,
            "VALIDATION": 1,
            "TEST": 1,
        },
    }


def test_incomplete_split_rejected():
    manifest = make_split_manifest()

    manifest["status"] = "INCOMPLETE"

    with pytest.raises(
        ValueError,
        match="split is incomplete",
    ):
        validate_split_manifest(manifest)


def test_operational_split_rejected():
    manifest = make_split_manifest()

    manifest["production_approval"] = True

    with pytest.raises(
        ValueError,
        match="split production approval",
    ):
        validate_split_manifest(manifest)


def test_complete_training_workflow(
    tmp_path,
    monkeypatch,
):
    partition = make_partition()

    original = make_original_record()

    target_path = tmp_path / "environmental_targets.jsonl"

    target_path.write_text(
        json.dumps(original) + "\n",
        encoding="utf-8",
    )

    target_hash = hashlib.sha256(target_path.read_bytes()).hexdigest()

    manifest = make_split_manifest(target_hash)

    manifest_path = tmp_path / "split_manifest.json"

    manifest_path.write_text(
        json.dumps(manifest),
        encoding="utf-8",
    )

    split_hash = hashlib.sha256(manifest_path.read_bytes()).hexdigest()

    dataset = FakeDataset(
        [partition],
        dataset_summary={
            "test_access_enabled": False,
            "split_manifest_sha256": split_hash,
            "parent_dataset_sha256": "b" * 64,
        },
    )

    def fake_loader(
        *,
        dataset_directory,
        split_directory,
        include_test,
    ):
        assert include_test is False

        return dataset

    monkeypatch.setattr(
        training_module,
        "load_environmental_dataset",
        fake_loader,
    )

    report = train_environmental_thresholds(
        dataset_directory=tmp_path,
        split_directory=tmp_path,
        original_target_file=target_path,
        config=AdaptiveThresholdConfig(
            minimum_observations=1,
            minimum_observed_days=1,
            minimum_distinct_values=1,
        ),
    )

    assert report["training_target_rows"] == 1

    assert report["available_profiles"] == 1

    assert report["total_reference_observations"] == 1

    assert report["validation_targets_used"] is False

    assert report["independent_test_targets_used"] is False

    assert report["production_approval"] is False

    assert report["reference_time_basis"] == "ACTUAL_OBSERVATION_TIMESTAMP"

    assert report["source_metadata_verified"] is False

    assert dataset.requests == ["TRAINING"]
