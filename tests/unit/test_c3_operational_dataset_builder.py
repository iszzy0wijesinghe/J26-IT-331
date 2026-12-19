"""Tests for point-in-time operational C3 dataset generation."""

import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from components.c3_forecasting.golden_reader import (
    GoldenDBReader,
    GoldenReadResult,
    GoldenRecord,
)
from components.c3_forecasting.live_feature_snapshot import (
    canonical_sha256,
)
from components.c3_forecasting.operational_dataset_builder import (
    OperationalDatasetConfig,
    build_operational_dataset,
    generate_forecast_origins,
    read_operational_dataset,
    write_operational_dataset,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from shared.enums.domain import (
    C1CredibilityLabel,
    C4TrustLabel,
    SourceOrigin,
)

ORIGIN = datetime(
    2026,
    12,
    19,
    10,
    0,
    tzinfo=UTC,
)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def make_config(**overrides):
    values = {
        "source_origin": SOURCE,
        "start_time": ORIGIN,
        "end_time": ORIGIN + timedelta(seconds=1),
        "label_cutoff": ORIGIN + timedelta(hours=2),
        "origin_stride_seconds": 1800,
        "horizons_seconds": (1800,),
    }

    values.update(overrides)

    return OperationalDatasetConfig.model_validate(
        values,
    )


def make_registry(
    include_sensor=True,
):
    data = load_sensor_registry().model_dump()

    data["sensors"] = []

    if include_sensor:
        data["sensors"].append(
            {
                "zone_id": "ZONE-A",
                "sensor_instance_id": "SM-01",
                "device_id": "DEVICE-SM-01",
                "family": "soil_moisture",
                "input_unit": "fraction",
                "enabled": True,
                "calibration_version": "test-1",
                "interval_seconds": 600,
            }
        )

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_record(
    *,
    minutes_from_origin,
    value,
    source_origin=SOURCE,
    **overrides,
):
    observed_at = ORIGIN + timedelta(
        minutes=minutes_from_origin,
    )

    values = {
        "golden_observation_id": (f"GOLD-{minutes_from_origin}"),
        "zone_id": "ZONE-A",
        "sensor_instance_id": "SM-01",
        "device_id": "DEVICE-SM-01",
        "observed_at": observed_at,
        "available_at": observed_at,
        "value": value,
        "unit": "fraction",
        "trust_label": C4TrustLabel.TRUSTED,
        "credibility_label": C1CredibilityLabel.CLEAN,
        "is_estimated": False,
        "quality_score": 1.0,
        "recovery_provenance": SimpleNamespace(
            value="PRIMARY",
        ),
        "c4_assessment_id": "C4-TEST",
        "c1_assessment_id": "C1-TEST",
        "c2_recovery_event_id": None,
    }

    stored_at = overrides.pop(
        "stored_at",
        observed_at,
    )

    values.update(overrides)

    # Isolated fixture with the observation fields consumed
    # by the existing GoldenRecord and timeline builder.
    observation = SimpleNamespace(**values)

    return GoldenRecord(
        event_id=f"EVENT-{minutes_from_origin}",
        source_origin=source_origin,
        stored_at=stored_at,
        observation=observation,
    )


def make_records():
    return [
        make_record(
            minutes_from_origin=-45,
            value=0.30,
        ),
        make_record(
            minutes_from_origin=-25,
            value=0.33,
        ),
        make_record(
            minutes_from_origin=-5,
            value=0.35,
        ),
        make_record(
            minutes_from_origin=30,
            value=0.40,
        ),
    ]


def build(
    records=None,
    registry=None,
    config=None,
):
    if records is None:
        records = make_records()

    if registry is None:
        registry = make_registry()

    if config is None:
        config = make_config()

    return build_operational_dataset(
        records=records,
        registry=registry,
        config=config,
    )


def test_default_origin_generation():
    assert generate_forecast_origins(make_config()) == (ORIGIN,)


def test_multiple_forecast_origins():
    config = make_config(
        end_time=ORIGIN + timedelta(hours=1),
    )

    origins = generate_forecast_origins(config)

    assert len(origins) == 2


def test_duplicate_horizons_rejected():
    with pytest.raises(ValueError):
        make_config(
            horizons_seconds=(1800, 1800),
        )


def test_invalid_horizon_rejected():
    with pytest.raises(ValueError):
        make_config(
            horizons_seconds=(-1,),
        )


def test_origin_limit():
    config = make_config(
        end_time=ORIGIN + timedelta(hours=1),
        maximum_origins=1,
    )

    with pytest.raises(ValueError):
        generate_forecast_origins(config)


def test_no_registered_primary_sensors():
    result = build(
        registry=make_registry(
            include_sensor=False,
        ),
    )

    assert result["status"] == ("NO_REGISTERED_PRIMARY_SENSORS")

    assert result["planned_example_count"] == 0


def test_empty_database():
    result = build(records=[])

    assert result["status"] == "NO_TRAINING_EXAMPLES"

    assert result["available_example_count"] == 0


def test_successful_training_example():
    result = build()

    assert result["status"] == ("DATASET_EXAMPLES_AVAILABLE")

    assert result["available_example_count"] == 1

    assert result["examples"][0]["actual_value"] == (pytest.approx(0.40))


def test_future_actual_not_used_as_feature():
    result = build()

    row = result["examples"][0]

    assert row["baseline_value"] == pytest.approx(
        0.35,
    )

    assert row["actual_value"] == pytest.approx(
        0.40,
    )

    sensor_row = result["feature_snapshots"][0]["feature_rows"][0]

    assert sensor_row["features"]["latest_value"] == (pytest.approx(0.35))

    assert "EVENT-30" not in sensor_row["input_event_ids"]


def test_multiple_dynamic_horizons():
    result = build(
        config=make_config(
            horizons_seconds=(
                1800,
                3600,
                86400,
            ),
        ),
    )

    assert result["planned_example_count"] == 3

    assert result["horizons_seconds"] == [
        1800,
        3600,
        86400,
    ]


def test_missing_actual_not_zero():
    result = build(
        records=make_records()[:-1],
    )

    row = result["examples"][0]

    assert row["actual_status"] == "ACTUAL_MISSING"
    assert row["actual_value"] is None

    assert not row["example_available"]


def test_pending_target():
    result = build(
        config=make_config(
            horizons_seconds=(86400,),
        ),
    )

    assert result["examples"][0]["actual_status"] == ("TARGET_PENDING")


def test_exact_target_timestamp_required():
    records = make_records()[:-1]

    records.append(
        make_record(
            minutes_from_origin=31,
            value=0.40,
        )
    )

    result = build(records=records)

    assert result["examples"][0]["actual_status"] == ("ACTUAL_MISSING")


def test_estimated_actual_excluded():
    records = make_records()[:-1]

    records.append(
        make_record(
            minutes_from_origin=30,
            value=0.40,
            is_estimated=True,
        )
    )

    result = build(records=records)

    assert result["examples"][0]["actual_status"] == ("ACTUAL_INELIGIBLE")

    assert not result["examples"][0]["actual_eligible"]


def test_zero_actual_preserved():
    records = make_records()[:-1]

    records.append(
        make_record(
            minutes_from_origin=30,
            value=0.0,
        )
    )

    result = build(records=records)

    assert result["examples"][0]["actual_value"] == 0.0

    assert result["examples"][0]["example_available"]


def test_future_persistence_excluded():
    records = make_records()[:-1]

    records.append(
        make_record(
            minutes_from_origin=30,
            value=0.40,
            stored_at=ORIGIN + timedelta(hours=3),
        )
    )

    result = build(records=records)

    assert result["examples"][0]["actual_value"] is None


def test_future_availability_excluded_from_inputs():
    records = make_records()

    records.append(
        make_record(
            minutes_from_origin=-1,
            value=0.99,
            available_at=ORIGIN + timedelta(minutes=5),
        )
    )

    result = build(records=records)

    assert result["examples"][0]["baseline_value"] == (pytest.approx(0.35))


def test_other_source_actual_excluded():
    records = make_records()[:-1]

    records.append(
        make_record(
            minutes_from_origin=30,
            value=0.40,
            source_origin=SourceOrigin.SIMULATED,
        )
    )

    result = build(records=records)

    assert result["examples"][0]["actual_value"] is None


def test_external_source_rejected():
    with pytest.raises(ValueError):
        make_config(
            source_origin=SourceOrigin.EXTERNAL,
        )


def test_planned_example_limit():
    with pytest.raises(ValueError):
        build(
            config=make_config(
                horizons_seconds=(1800, 3600),
                maximum_planned_examples=1,
            ),
        )


def test_input_record_limit():
    with pytest.raises(ValueError):
        build(
            config=make_config(
                maximum_input_records=1,
            ),
        )


def test_actual_provenance_preserved():
    result = build()

    row = result["examples"][0]

    assert row["actual_event_id"] == "EVENT-30"

    assert row["actual_observation_id"] == "GOLD-30"

    assert row["actual_observed_at"] == (ORIGIN + timedelta(minutes=30)).isoformat()


def test_training_partition_unassigned():
    result = build()

    assert result["examples"][0]["partition"] == ("UNASSIGNED")

    assert not result["chronological_split_completed"]

    assert not result["model_training_authorized"]


def test_reader_called_once():
    reader = Mock(spec=GoldenDBReader)

    reader.read.return_value = GoldenReadResult(
        records=make_records(),
        rejected_records=[],
    )

    result = read_operational_dataset(
        reader=reader,
        registry=make_registry(),
        config=make_config(),
    )

    assert result["available_example_count"] == 1

    reader.read.assert_called_once()


def test_dataset_checksum():
    result = build()

    expected = result.pop("dataset_sha256")

    assert canonical_sha256(result) == expected


def test_deterministic_dataset():
    first = build()

    second = build()

    assert first == second


def test_dataset_persistence(tmp_path):
    dataset = build()

    path = tmp_path / "dataset.json"

    write_operational_dataset(
        dataset,
        path,
    )

    loaded = json.loads(
        path.read_text(
            encoding="utf-8",
        )
    )

    assert loaded == dataset


def test_existing_dataset_preserved(tmp_path):
    path = tmp_path / "dataset.json"

    path.write_text(
        "existing-content",
        encoding="utf-8",
    )

    with pytest.raises(FileExistsError):
        write_operational_dataset(
            build(),
            path,
        )

    assert (
        path.read_text(
            encoding="utf-8",
        )
        == "existing-content"
    )


def test_no_model_training_or_production_approval():
    result = build()

    assert not result["model_training_authorized"]
    assert not result["models_trained"]
    assert not result["production_approval"]
