"""Tests for GeoNex C3 supervised dataset generation."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from components.c3_forecasting.dataset_builder import (
    HistoricalDatasetBuilder,
    generate_forecast_origins,
)
from components.c3_forecasting.dataset_config import (
    DatasetConfig,
    load_dataset_config,
)
from components.c3_forecasting.golden_reader import (
    GoldenRowParser,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from shared.enums import SourceOrigin

ORIGIN = datetime(
    2026,
    12,
    15,
    8,
    0,
    tzinfo=UTC,
)

CUTOFF = ORIGIN + timedelta(hours=4)

SOURCE = SourceOrigin.PHYSICAL_DEMO


def make_registry():

    data = load_sensor_registry().model_dump()

    data["sensors"] = [
        {
            "zone_id": "Z01",
            "sensor_instance_id": "SM-001",
            "device_id": "DEVICE-001",
            "family": "soil_moisture",
            "input_unit": "%",
            "calibration_version": "test-v1",
        }
    ]

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_config(**overrides):

    data = load_dataset_config().model_dump()

    data["candidate_horizons_seconds"] = [
        900,
        1800,
    ]

    data.update(overrides)

    return DatasetConfig.model_validate(data)


def make_record(
    number,
    minutes,
    value,
    *,
    source=SOURCE,
    credibility="CLEAN",
    trust="TRUSTED",
    availability_delay=5,
    persistence_delay=5,
    estimated=False,
):

    observed_at = ORIGIN + timedelta(minutes=minutes)

    available_at = observed_at + timedelta(seconds=availability_delay)

    stored_at = available_at + timedelta(seconds=persistence_delay)

    row = {
        "event_id": f"G:dataset-{number}",
        "schema_version": "1.0",
        "component": "GOLDEN",
        "event_type": "OBSERVATION",
        "zone_id": "Z01",
        "device_id": "DEVICE-001",
        "observation_id": f"OBS-{number}",
        "source_origin": source.value,
        "correlation_id": f"CORR-{number}",
        "occurred_at": available_at,
        "stored_at": stored_at,
        "payload": {
            "golden_observation_id": (f"dataset-{number}"),
            "sensor_instance_id": "SM-001",
            "observed_at": (observed_at.isoformat()),
            "available_at": (available_at.isoformat()),
            "value": value,
            "unit": "%",
            "recovery_provenance": ("FUSED" if estimated else "DIRECT"),
            "trust_label": trust,
            "credibility_label": credibility,
            "quality_score": 0.95,
            "is_estimated": estimated,
            "c4_assessment_id": f"C4-{number}",
            "c1_assessment_id": f"C1-{number}",
            "c2_recovery_event_id": (f"C2-{number}" if estimated else None),
        },
    }

    return GoldenRowParser().parse(row)


def sample_records():

    return [
        make_record(1, -30, 30.0),
        make_record(2, -20, 35.0),
        make_record(3, -10, 45.0),
        make_record(4, 15, 49.0),
        make_record(5, 30, 53.0),
    ]


def build_dataset(
    records=None,
    *,
    config=None,
    cutoff=CUTOFF,
    end_time=None,
    source=SOURCE,
):

    builder = HistoricalDatasetBuilder(
        registry=make_registry(),
        config=(config if config is not None else make_config()),
    )

    return builder.build(
        (sample_records() if records is None else records),
        start_time=ORIGIN,
        end_time=(ORIGIN + timedelta(minutes=1) if end_time is None else end_time),
        label_cutoff=cutoff,
        source_origin=source,
    )


def test_default_configuration():

    config = load_dataset_config()

    assert config.dataset_version == "1.0.0"

    assert len(config.candidate_horizons_seconds) == 8


def test_invalid_horizon():

    with pytest.raises(ValidationError):
        make_config(candidate_horizons_seconds=[0])


def test_duplicate_horizons():

    with pytest.raises(ValidationError):
        make_config(
            candidate_horizons_seconds=[
                900,
                900,
            ]
        )


def test_sorted_horizons():

    config = make_config(
        candidate_horizons_seconds=[
            1800,
            300,
            900,
        ]
    )

    assert config.candidate_horizons_seconds == (300, 900, 1800)


def test_generate_origins():

    origins = generate_forecast_origins(
        start_time=ORIGIN,
        end_time=(ORIGIN + timedelta(hours=1)),
        stride_seconds=900,
        maximum_origins=10,
    )

    assert len(origins) == 4

    assert origins[0] == ORIGIN


def test_origin_limit():

    with pytest.raises(ValueError):
        generate_forecast_origins(
            start_time=ORIGIN,
            end_time=(ORIGIN + timedelta(hours=1)),
            stride_seconds=900,
            maximum_origins=2,
        )


def test_multiple_horizon_examples():

    dataset = build_dataset()

    assert dataset.total_examples == 2

    assert dataset.horizons == (
        900,
        1800,
    )


def test_target_normalization():

    dataset = build_dataset()

    assert dataset.examples[0].target_value == (pytest.approx(0.49))

    assert dataset.examples[1].target_value == (pytest.approx(0.53))


def test_historical_features():

    dataset = build_dataset()

    for example in dataset.examples:
        assert example.features["sensor__latest_value"] == pytest.approx(0.45)


def test_future_target_not_in_inputs():

    dataset = build_dataset()

    for example in dataset.examples:
        assert example.target_event_id not in example.input_event_ids

        assert example.input_event_ids == (
            "G:dataset-1",
            "G:dataset-2",
            "G:dataset-3",
        )


def test_horizon_feature():

    dataset = build_dataset()

    for example in dataset.examples:
        assert example.features["horizon_seconds"] == example.horizon_seconds

        assert (example.target_at - example.forecast_origin).total_seconds() == (
            example.horizon_seconds
        )


def test_future_observation_excluded():

    records = sample_records()

    records.append(
        make_record(
            6,
            5,
            99.0,
        )
    )

    dataset = build_dataset(records)

    assert dataset.examples[0].features["sensor__latest_value"] == pytest.approx(0.45)


def test_late_available_input_excluded():

    records = sample_records()

    records.append(
        make_record(
            6,
            -5,
            99.0,
            availability_delay=600,
        )
    )

    dataset = build_dataset(records)

    assert dataset.examples[0].features["sensor__latest_value"] == pytest.approx(0.45)


def test_late_persisted_input_excluded():

    records = sample_records()

    records.append(
        make_record(
            6,
            -5,
            99.0,
            persistence_delay=600,
        )
    )

    dataset = build_dataset(records)

    assert dataset.examples[0].features["sensor__latest_value"] == pytest.approx(0.45)


def test_missing_future_target():

    records = sample_records()[:-1]

    dataset = build_dataset(records)

    assert dataset.total_examples == 1

    assert dataset.skipped_reasons["missing_exact_target"] == 1


def test_anomalous_target_excluded():

    records = sample_records()

    records[3] = make_record(
        4,
        15,
        99.0,
        credibility="ANOMALY",
    )

    dataset = build_dataset(records)

    assert dataset.total_examples == 1

    assert dataset.examples[0].horizon_seconds == (1800)


def test_untrusted_target_excluded():

    records = sample_records()

    records[3] = make_record(
        4,
        15,
        49.0,
        trust="UNTRUSTED",
    )

    dataset = build_dataset(records)

    assert dataset.total_examples == 1


def test_estimated_target_excluded():

    records = sample_records()

    records[3] = make_record(
        4,
        15,
        49.0,
        estimated=True,
    )

    dataset = build_dataset(records)

    assert dataset.total_examples == 1


def test_unmatured_target():

    cutoff = ORIGIN + timedelta(minutes=20)

    dataset = build_dataset(cutoff=cutoff)

    assert dataset.total_examples == 1

    assert dataset.skipped_reasons["target_not_matured"] == 1


def test_target_persisted_after_cutoff():

    records = sample_records()

    records[3] = make_record(
        4,
        15,
        49.0,
        persistence_delay=20000,
    )

    dataset = build_dataset(records)

    assert dataset.total_examples == 1


def test_source_origin_isolation():

    records = sample_records()

    records.append(
        make_record(
            6,
            15,
            99.0,
            source=SourceOrigin.SYNTHETIC,
        )
    )

    dataset = build_dataset(records)

    assert dataset.total_examples == 2

    assert dataset.examples[0].target_value == (pytest.approx(0.49))

    assert all(example.source_origin == SOURCE for example in dataset.examples)


def test_insufficient_history():

    records = sample_records()[2:]

    dataset = build_dataset(records)

    assert dataset.total_examples == 0

    assert dataset.skipped_reasons["insufficient_history"] == 1


def test_invalid_normalized_target():

    records = sample_records()

    records[3] = make_record(
        4,
        15,
        150.0,
    )

    dataset = build_dataset(records)

    assert dataset.total_examples == 1

    assert dataset.skipped_reasons["invalid_target"] == 1


def test_zone_context_features():

    dataset = build_dataset()

    features = dataset.examples[0].features

    assert features["context__soil_moisture__mean"] == pytest.approx(0.45)


def test_missingness_features():

    dataset = build_dataset()

    features = dataset.examples[0].features

    assert features["reporting__unknown_schedule_seconds"] == 604800.0

    assert features["reporting__missing_fraction"] is None


def test_empty_dataset():

    dataset = build_dataset([])

    assert dataset.total_examples == 0

    assert dataset.skipped_reasons["origin_without_features"] == 1


def test_dataset_provenance():

    dataset = build_dataset()

    example = dataset.examples[0]

    assert example.dataset_version == "1.0.0"

    assert example.registry_version == "1.0.0"

    assert example.calibration_version == "test-v1"

    assert example.target_event_id == "G:dataset-4"

    assert example.target_stored_at <= dataset.label_cutoff


def test_dataset_summary():

    dataset = build_dataset()

    summary = dataset.summary()

    assert summary["total_examples"] == 2

    assert summary["families"] == ["soil_moisture"]

    assert summary["zones"] == ["Z01"]


def test_maximum_example_limit():

    with pytest.raises(ValueError):
        build_dataset(config=make_config(maximum_examples=1))


def test_disable_optional_features():

    dataset = build_dataset(
        config=make_config(
            include_zone_features=False,
            include_missingness_features=False,
        )
    )

    features = dataset.examples[0].features

    assert not any(name.startswith("context__") for name in features)

    assert not any(name.startswith("reporting__") for name in features)


def test_lookback_must_cover_feature_windows():

    with pytest.raises(ValueError):
        HistoricalDatasetBuilder(
            registry=make_registry(),
            config=make_config(lookback_seconds=3600),
        )


def test_conflicting_target_excluded():

    records = sample_records()

    records.append(
        make_record(
            6,
            15,
            90.0,
        )
    )

    dataset = build_dataset(records)

    assert dataset.total_examples == 1

    assert dataset.examples[0].horizon_seconds == (1800)
