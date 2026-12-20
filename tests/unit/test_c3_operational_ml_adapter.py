"""Tests for operational ML input adaptation."""

from copy import deepcopy
from datetime import UTC, datetime, timedelta

import numpy as np
import pytest

from components.c3_forecasting import (
    operational_ml_adapter as adapter,
)

ORIGIN = datetime(
    2026,
    12,
    1,
    tzinfo=UTC,
)

SCHEMA_HASH = "a" * 64

ZONE_SCHEMA_HASH = "b" * 64


def make_example(index: int) -> dict:
    origin = ORIGIN + timedelta(hours=index * 2)

    target = origin + timedelta(minutes=30)

    return {
        "example_id": f"example-{index}",
        "source_origin": "PHYSICAL_DEMO",
        "zone_id": "ZONE-A",
        "sensor_instance_id": "SM-01",
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "calibration_version": "1.0.0",
        "forecast_origin": origin.isoformat(),
        "target_at": target.isoformat(),
        "horizon_seconds": 1800,
        "feature_snapshot_sha256": f"snapshot-{index}",
        "example_available": True,
        "actual_eligible": True,
        "actual_is_estimated": False,
        "actual_value": 0.30 + index * 0.01,
        "baseline_value": 0.29 + index * 0.01,
        "actual_observation_id": f"actual-{index}",
        "actual_available_at": target.isoformat(),
    }


def make_snapshot(
    example: dict,
    *,
    include_zone: bool = True,
) -> dict:
    sensor_row = {
        "source_origin": example["source_origin"],
        "zone_id": example["zone_id"],
        "sensor_instance_id": example["sensor_instance_id"],
        "family": example["family"],
        "canonical_unit": example["canonical_unit"],
        "calibration_version": example["calibration_version"],
        "forecast_origin": example["forecast_origin"],
        "feature_schema_sha256": SCHEMA_HASH,
        "features": {
            "soil_trend": None,
            "latest_value": example["baseline_value"],
        },
    }

    zone_row = {
        "source_origin": example["source_origin"],
        "zone_id": example["zone_id"],
        "forecast_origin": example["forecast_origin"],
        "feature_schema_sha256": ZONE_SCHEMA_HASH,
        "features": {
            "rainfall_mean": 2.5,
            "soil_moisture_mean": 0.32,
        },
    }

    return {
        "snapshot_sha256": (example["feature_snapshot_sha256"]),
        "source_origin": example["source_origin"],
        "forecast_origin": example["forecast_origin"],
        "registry_sha256": "1" * 64,
        "readiness_policy_sha256": "2" * 64,
        "feature_config_sha256": "3" * 64,
        "cross_sensor_config_sha256": "4" * 64,
        "feature_rows": [sensor_row],
        "zone_feature_rows": ([zone_row] if include_zone else []),
    }


@pytest.fixture
def examples():
    return [make_example(index) for index in range(6)]


@pytest.fixture
def snapshots(examples):
    return {example["feature_snapshot_sha256"]: (make_snapshot(example)) for example in examples}


@pytest.fixture
def summary():
    return {
        "source_origin": "PHYSICAL_DEMO",
        "zone_id": "ZONE-A",
        "sensor_instance_id": "SM-01",
        "family": "soil_moisture",
        "canonical_unit": "fraction",
        "calibration_version": "1.0.0",
        "horizon_seconds": 1800,
        "planned_training_examples": 3,
        "planned_validation_examples": 2,
        "planned_test_examples": 1,
        "minimum_split_counts_satisfied": True,
    }


def prepare(
    examples,
    snapshots,
    summary,
):
    return adapter.prepare_group(
        summary=summary,
        training_examples=examples[:3],
        validation_examples=examples[3:5],
        snapshots=snapshots,
        dataset_sha256="c" * 64,
        split_sha256="d" * 64,
    )


def test_numeric_feature():
    assert adapter.numeric_value(2.5) == 2.5


def test_zero_is_preserved():
    assert adapter.numeric_value(0) == 0.0


def test_missing_feature():
    assert np.isnan(adapter.numeric_value(None))


@pytest.mark.parametrize(
    "value",
    [
        True,
        "2.5",
        float("nan"),
        float("inf"),
        float("-inf"),
    ],
)
def test_invalid_numeric_feature(value):
    with pytest.raises(ValueError):
        adapter.numeric_value(value)


def test_missing_actual_rejected():
    with pytest.raises(ValueError):
        adapter.required_numeric(None)


def test_timezone_required():
    with pytest.raises(ValueError):
        adapter.parse_timestamp("2026-12-01T12:00:00")


def test_prepare_operational_group(
    examples,
    snapshots,
    summary,
):
    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert result.training.sample_count == 3

    assert result.validation.sample_count == 2

    assert result.training.partition == "TRAINING"

    assert result.validation.partition == "VALIDATION"


def test_sensor_and_zone_features(
    examples,
    snapshots,
    summary,
):
    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert len(result.feature_references) == 4

    assert result.training.X.shape == (3, 4)

    assert result.validation.X.shape == (2, 4)


def test_deterministic_feature_order(
    examples,
    snapshots,
    summary,
):
    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert result.training.feature_names == (
        "sensor::SM-01::latest_value",
        "sensor::SM-01::soil_trend",
        "zone::rainfall_mean",
        "zone::soil_moisture_mean",
    )

    assert result.training.feature_names == result.validation.feature_names


def test_missing_values_preserved(
    examples,
    snapshots,
    summary,
):
    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert np.isnan(result.training.X[:, 1]).all()


def test_expected_target_values(
    examples,
    snapshots,
    summary,
):
    result = prepare(
        examples,
        snapshots,
        summary,
    )

    np.testing.assert_allclose(
        result.training.y,
        [0.30, 0.31, 0.32],
    )


def test_persistence_values(
    examples,
    snapshots,
    summary,
):
    result = prepare(
        examples,
        snapshots,
        summary,
    )

    np.testing.assert_allclose(
        result.training.persistence_predictions,
        [0.29, 0.30, 0.31],
    )


def test_sensor_only_inputs(
    examples,
    snapshots,
    summary,
):
    for snapshot in snapshots.values():
        snapshot["zone_feature_rows"] = []

    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert len(result.feature_references) == 2

    assert result.training.X.shape == (3, 2)


def test_validation_does_not_define_features(
    examples,
    snapshots,
    summary,
):
    for index in range(3):
        snapshots[f"snapshot-{index}"]["zone_feature_rows"] = []

    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert len(result.feature_references) == 2


def test_feature_schema_change(
    examples,
    snapshots,
    summary,
):
    snapshots["snapshot-3"]["feature_rows"][0]["feature_schema_sha256"] = "e" * 64

    with pytest.raises(
        ValueError,
        match="Feature schema changed",
    ):
        prepare(
            examples,
            snapshots,
            summary,
        )


def test_configuration_change(
    examples,
    snapshots,
    summary,
):
    snapshots["snapshot-3"]["registry_sha256"] = "f" * 64

    with pytest.raises(
        ValueError,
        match="configuration changed",
    ):
        prepare(
            examples,
            snapshots,
            summary,
        )


def test_required_zone_row_missing(
    examples,
    snapshots,
    summary,
):
    snapshots["snapshot-3"]["zone_feature_rows"] = []

    with pytest.raises(
        ValueError,
        match="feature scope unavailable",
    ):
        prepare(
            examples,
            snapshots,
            summary,
        )


def test_wrong_source_rejected(
    examples,
    snapshots,
    summary,
):
    snapshots["snapshot-3"]["source_origin"] = "SYNTHETIC"

    with pytest.raises(ValueError):
        prepare(
            examples,
            snapshots,
            summary,
        )


def test_calibration_mismatch(
    examples,
    snapshots,
    summary,
):
    examples[3]["calibration_version"] = "2.0.0"

    with pytest.raises(ValueError):
        prepare(
            examples,
            snapshots,
            summary,
        )


def test_estimated_actual_rejected(
    examples,
    snapshots,
    summary,
):
    examples[0]["actual_is_estimated"] = True

    with pytest.raises(
        ValueError,
        match="Estimated actual",
    ):
        prepare(
            examples,
            snapshots,
            summary,
        )


def test_ineligible_actual_rejected(
    examples,
    snapshots,
    summary,
):
    examples[0]["actual_eligible"] = False

    with pytest.raises(
        ValueError,
        match="Ineligible actual",
    ):
        prepare(
            examples,
            snapshots,
            summary,
        )


def test_independent_test_not_exposed(
    examples,
    snapshots,
    summary,
):
    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert not hasattr(result, "test")

    assert "example-5" not in (result.training.row_ids + result.validation.row_ids)

    assert result.summary()["independent_test_loaded"] is False


def test_coverage(
    examples,
    snapshots,
    summary,
):
    summary["planned_validation_examples"] = 4

    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert result.summary()["validation_coverage"] == 0.5


def test_parent_inputs_unchanged(
    examples,
    snapshots,
    summary,
):
    original_examples = deepcopy(examples)

    original_snapshots = deepcopy(snapshots)

    prepare(
        examples,
        snapshots,
        summary,
    )

    assert examples == original_examples

    assert snapshots == original_snapshots


def test_dynamic_horizon(
    examples,
    snapshots,
    summary,
):
    horizon = 3600

    summary["horizon_seconds"] = horizon

    for example in examples:
        example["horizon_seconds"] = horizon

        origin = adapter.parse_timestamp(example["forecast_origin"])

        target = origin + timedelta(seconds=horizon)

        example["target_at"] = target.isoformat()

        example["actual_available_at"] = target.isoformat()

    result = prepare(
        examples,
        snapshots,
        summary,
    )

    assert result.group.horizon_seconds == horizon


def test_empty_inputs_report():
    result = adapter.OperationalMLInputs(
        source_origin="PHYSICAL_DEMO",
        dataset_sha256="a" * 64,
        split_sha256="b" * 64,
        groups=(),
        rejected_groups=(),
    )

    report = result.summary()

    assert report["status"] == "NO_ELIGIBLE_SPLIT_GROUPS"

    assert report["prepared_group_count"] == 0

    assert report["models_trained"] is False

    assert report["production_approval"] is False


def test_split_tampering_rejected(
    monkeypatch,
):
    split = {
        "configuration": {},
        "split_sha256": "invalid",
    }

    monkeypatch.setattr(
        adapter,
        "build_operational_dataset_split",
        lambda **kwargs: {
            "configuration": {},
            "split_sha256": "verified",
        },
    )

    with pytest.raises(
        ValueError,
        match="split integrity",
    ):
        adapter.build_operational_ml_inputs(
            dataset={},
            split=split,
        )


def test_operational_adapter_execution(
    examples,
    snapshots,
    summary,
    monkeypatch,
):
    dataset = {
        "source_origin": "PHYSICAL_DEMO",
        "dataset_sha256": "a" * 64,
        "feature_snapshots": list(snapshots.values()),
        "examples": examples,
    }

    assignments = []

    for index, example in enumerate(examples):
        if index < 3:
            partition = "TRAINING"

        elif index < 5:
            partition = "VALIDATION"

        else:
            partition = "TEST"

        assignments.append(
            {
                "example_id": example["example_id"],
                "source_origin": example["source_origin"],
                "zone_id": example["zone_id"],
                "sensor_instance_id": (example["sensor_instance_id"]),
                "horizon_seconds": (example["horizon_seconds"]),
                "partition": partition,
            }
        )

    split = {
        "configuration": {},
        "split_sha256": "b" * 64,
        "groups": [summary],
        "assignments": assignments,
    }

    # Isolate the adapter from the already-tested
    # chronological dataset splitter.

    monkeypatch.setattr(
        adapter,
        "build_operational_dataset_split",
        lambda **kwargs: deepcopy(split),
    )

    result = adapter.build_operational_ml_inputs(
        dataset=dataset,
        split=split,
    )

    assert len(result.groups) == 1

    report = result.summary()

    assert report["status"] == "ML_INPUTS_PREPARED"

    assert report["total_training_examples"] == 3

    assert report["total_validation_examples"] == 2

    assert report["independent_test_loaded"] is False

    assert report["models_trained"] is False
