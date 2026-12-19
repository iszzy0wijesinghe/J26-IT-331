"""Tests for chronological operational C3 dataset splitting."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import pytest

from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
)
from components.c3_forecasting.operational_dataset_builder import (
    DATASET_VERSION,
    OperationalDatasetConfig,
)
from components.c3_forecasting.operational_dataset_splitter import (
    OperationalSplitConfig,
    build_operational_dataset_split,
    write_split_report,
)
from shared.enums.domain import SourceOrigin


START = datetime(
    2026,
    12,
    1,
    tzinfo=UTC,
)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def rehash(dataset):
    dataset.pop("dataset_sha256", None)

    dataset["dataset_sha256"] = canonical_sha256(
        dataset,
    )

    return dataset


def make_dataset(
    *,
    origin_count=10,
    horizon_seconds=1800,
    include_examples=True,
):
    config = OperationalDatasetConfig(
        source_origin=SOURCE,
        start_time=START,
        end_time=START + timedelta(hours=origin_count),
        label_cutoff=START + timedelta(days=10),
        origin_stride_seconds=3600,
        horizons_seconds=(horizon_seconds,),
    )

    snapshots = []
    examples = []

    if include_examples:

        for index in range(origin_count):

            origin = START + timedelta(hours=index)

            target_at = origin + timedelta(
                seconds=horizon_seconds,
            )

            snapshot = {
                "source_origin": SOURCE.value,
                "forecast_origin": origin.isoformat(),
                "feature_rows": [
                    {
                        "zone_id": "ZONE-A",
                        "sensor_instance_id": "SM-01",
                        "family": "soil_moisture",
                        "canonical_unit": "fraction",
                        "calibration_version": "test-1",
                        "features": {
                            "latest_value": 0.30,
                        },
                    }
                ],
            }

            snapshot["snapshot_sha256"] = (
                canonical_sha256(snapshot)
            )

            snapshots.append(snapshot)

            row = {
                "source_origin": SOURCE.value,
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "family": "soil_moisture",
                "canonical_unit": "fraction",
                "calibration_version": "test-1",
                "forecast_origin": origin.isoformat(),
                "target_at": target_at.isoformat(),
                "horizon_seconds": horizon_seconds,
                "feature_snapshot_sha256": (
                    snapshot["snapshot_sha256"]
                ),
                "feature_row_available": True,
                "actual_status": "ACTUAL_AVAILABLE",
                "actual_value": 0.32,
                "actual_observation_id": f"GOLD-{index}",
                "actual_event_id": f"EVENT-{index}",
                "actual_observed_at": target_at.isoformat(),
                "actual_available_at": target_at.isoformat(),
                "actual_stored_at": target_at.isoformat(),
                "actual_eligible": True,
                "actual_is_estimated": False,
                "example_available": True,
                "partition": "UNASSIGNED",
            }

            row["example_id"] = canonical_sha256({
                "source_origin": row["source_origin"],
                "zone_id": row["zone_id"],
                "sensor_instance_id": row["sensor_instance_id"],
                "forecast_origin": row["forecast_origin"],
                "horizon_seconds": horizon_seconds,
            })

            examples.append(row)

    dataset = {
        "dataset_version": DATASET_VERSION,
        "source_origin": SOURCE.value,
        "configuration": config.model_dump(mode="json"),
        "forecast_origin_count": origin_count,
        "planned_example_count": len(examples),
        "available_example_count": len(examples),
        "feature_snapshot_count": len(snapshots),
        "chronological_split_completed": False,
        "model_training_authorized": False,
        "models_trained": False,
        "predictions_generated": False,
        "production_approval": False,
        "feature_snapshots": snapshots,
        "examples": examples,
    }

    return rehash(dataset)


def split(dataset=None, config=None):
    if dataset is None:
        dataset = make_dataset()

    return build_operational_dataset_split(
        dataset=dataset,
        config=config,
    )


def test_default_split_configuration():
    config = OperationalSplitConfig()

    assert config.training_fraction == 0.60
    assert config.validation_fraction == 0.20


def test_invalid_fractions():
    with pytest.raises(ValueError):
        OperationalSplitConfig(
            training_fraction=0.80,
            validation_fraction=0.30,
        )


def test_default_partition_counts():
    result = split()

    assert result["training_example_count"] == 6
    assert result["validation_example_count"] == 2
    assert result["test_example_count"] == 2


def test_chronological_boundaries():
    result = split()

    assert result["validation_start"] == (
        START + timedelta(hours=6)
    ).isoformat()

    assert result["test_start"] == (
        START + timedelta(hours=8)
    ).isoformat()


def test_custom_split_fractions():
    result = split(
        config=OperationalSplitConfig(
            training_fraction=0.50,
            validation_fraction=0.30,
        ),
    )

    assert result["training_example_count"] == 5
    assert result["validation_example_count"] == 3
    assert result["test_example_count"] == 2


def test_training_target_boundary_purge():
    result = split(
        dataset=make_dataset(
            horizon_seconds=7200,
        )
    )

    purged = [
        row
        for row in result["assignments"]
        if row["planned_partition"] == "TRAINING"
        and row["partition"] == "PURGED"
    ]

    assert len(purged) == 2


def test_validation_target_boundary_purge():
    result = split(
        dataset=make_dataset(
            horizon_seconds=7200,
        )
    )

    assert result["validation_example_count"] == 0

    assert any(
        row["planned_partition"] == "VALIDATION"
        and row["partition"] == "PURGED"
        for row in result["assignments"]
    )


def test_delayed_actual_label_purged():
    dataset = make_dataset()

    dataset["examples"][5]["actual_available_at"] = (
        START + timedelta(hours=6)
    ).isoformat()

    rehash(dataset)

    result = split(dataset=dataset)

    assert any(
        row["reason"] == (
            "ACTUAL_AVAILABLE_AFTER_PARTITION_BOUNDARY"
        )
        for row in result["assignments"]
    )


def test_embargo_purging():
    result = split(
        config=OperationalSplitConfig(
            embargo_seconds=1800,
        )
    )

    assert result["purged_example_count"] == 2


def test_empty_dataset():
    result = split(
        dataset=make_dataset(
            include_examples=False,
        )
    )

    assert result["status"] == "NO_AVAILABLE_EXAMPLES"
    assert result["training_example_count"] == 0


def test_insufficient_origins():
    result = split(
        dataset=make_dataset(
            origin_count=2,
        )
    )

    assert result["status"] == (
        "INSUFFICIENT_FORECAST_ORIGINS"
    )

    assert result["unassigned_example_count"] == 2


def test_missing_actual_assignment():
    dataset = make_dataset()

    row = dataset["examples"][0]

    row["actual_eligible"] = False
    row["example_available"] = False
    row["actual_value"] = None
    row["actual_status"] = "ACTUAL_MISSING"

    dataset["available_example_count"] -= 1

    rehash(dataset)

    result = split(dataset=dataset)

    assert result["unavailable_example_count"] == 1


def test_insufficient_group_counts():
    result = split()

    assert result["status"] == (
        "INSUFFICIENT_SPLIT_EVIDENCE"
    )

    assert result["sufficient_split_group_count"] == 0


def test_sufficient_group_counts():
    result = split(
        config=OperationalSplitConfig(
            minimum_training_examples=2,
            minimum_validation_examples=2,
            minimum_test_examples=2,
        ),
    )

    assert result["sufficient_split_group_count"] == 1

    assert result["status"] == "SPLIT_GROUPS_AVAILABLE"


def test_dataset_checksum_rejected():
    dataset = make_dataset()

    dataset["source_origin"] = "SIMULATED"

    with pytest.raises(ValueError):
        split(dataset=dataset)


def test_missing_snapshot_rejected():
    dataset = make_dataset()

    dataset["examples"][0]["feature_snapshot_sha256"] = (
        "9" * 64
    )

    rehash(dataset)

    with pytest.raises(ValueError):
        split(dataset=dataset)


def test_incorrect_target_timestamp_rejected():
    dataset = make_dataset()

    dataset["examples"][0]["target_at"] = (
        START + timedelta(hours=5)
    ).isoformat()

    rehash(dataset)

    with pytest.raises(ValueError):
        split(dataset=dataset)


def test_duplicate_example_rejected():
    dataset = make_dataset()

    dataset["examples"].append(
        deepcopy(dataset["examples"][0])
    )

    dataset["planned_example_count"] += 1
    dataset["available_example_count"] += 1

    rehash(dataset)

    with pytest.raises(ValueError):
        split(dataset=dataset)


def test_estimated_actual_rejected():
    dataset = make_dataset()

    dataset["examples"][0]["actual_is_estimated"] = True

    rehash(dataset)

    with pytest.raises(ValueError):
        split(dataset=dataset)


def test_parent_dataset_unchanged():
    dataset = make_dataset()

    original = deepcopy(dataset)

    split(dataset=dataset)

    assert dataset == original


def test_split_checksum():
    result = split()

    checksum = result.pop("split_sha256")

    assert canonical_sha256(result) == checksum


def test_deterministic_split():
    assert split() == split()


def test_split_report_persistence(tmp_path):
    result = split()

    output = tmp_path / "split.json"

    write_split_report(
        result,
        output,
    )

    assert output.exists()


def test_existing_split_not_overwritten(tmp_path):
    output = tmp_path / "split.json"

    output.write_text(
        "existing",
        encoding="utf-8",
    )

    with pytest.raises(FileExistsError):
        write_split_report(
            split(),
            output,
        )

    assert output.read_text(
        encoding="utf-8",
    ) == "existing"


def test_no_automatic_training_authorization():
    result = split(
        config=OperationalSplitConfig(
            minimum_training_examples=2,
            minimum_validation_examples=2,
            minimum_test_examples=2,
        ),
    )

    assert result["sufficient_split_group_count"] == 1

    assert not result["model_training_authorized"]
    assert not result["production_approval"]