"""Tests for Hollin Hill research ingestion."""

import hashlib
import json
from datetime import UTC, datetime

import pytest

from components.c3_forecasting.hollin_hill_config import (
    CONFIG_VERSION,
    MOISTURE_COLUMNS,
    build_hollin_hill_registry,
    build_moisture_mapping,
    build_research_metadata,
    generate_hollin_hill_configuration,
)
from components.c3_forecasting.hollin_hill_ingestion import (
    build_hollin_hill_replay_config,
    ingest_hollin_hill_moisture,
)
from shared.enums import SourceOrigin


@pytest.fixture
def source(tmp_path):

    path = tmp_path / "Moisture_20cm_all_locations.csv"

    header = ",".join(["datetime", *MOISTURE_COLUMNS.values()])

    rows = [
        header,
        "2021-01-01 00:00:00+00:00,0.25,0.30,,0.35,0.40",
        "2021-01-01 00:30:00+00:00,0.26,0.31,0.32,0.36,0.41",
        "2021-01-01 01:00:00+00:00,0.27,0.32,0.33,0.37,0.42",
    ]

    path.write_text(
        "\n".join(rows) + "\n",
        encoding="utf-8",
    )

    return path


@pytest.fixture
def ingested(source):

    digest = hashlib.sha256(source.read_bytes()).hexdigest()

    return ingest_hollin_hill_moisture(
        source,
        imported_at=datetime(
            2026,
            12,
            16,
            tzinfo=UTC,
        ),
        expected_source_sha256=digest,
    )


def test_registry_version():

    registry = build_hollin_hill_registry()

    assert registry.registry_version == CONFIG_VERSION


def test_five_registered_sensors():

    registry = build_hollin_hill_registry()

    assert len(registry.sensors) == 5


def test_locations_remain_separate():

    registry = build_hollin_hill_registry()

    assert len({sensor.zone_id for sensor in registry.sensors}) == 5


def test_sensor_measurement_family():

    registry = build_hollin_hill_registry()

    assert all(sensor.family == "soil_moisture" for sensor in registry.sensors)


def test_sensor_input_units():

    registry = build_hollin_hill_registry()

    assert all(sensor.input_unit == "fraction" for sensor in registry.sensors)


def test_original_sampling_interval():

    registry = build_hollin_hill_registry()

    assert all(sensor.interval_seconds == 1800 for sensor in registry.sensors)


def test_original_csv_columns():

    mapping = build_moisture_mapping()

    assert {sensor.value_column for sensor in mapping.sensors} == set(MOISTURE_COLUMNS.values())


def test_timestamp_configuration():

    mapping = build_moisture_mapping()

    assert mapping.timestamp_column == "datetime"

    assert mapping.source_timezone == "UTC"

    assert "%z" in mapping.timestamp_format


def test_research_metadata():

    metadata = build_research_metadata()

    assert metadata["dataset_kind"] == "REAL_EXTERNAL_OBSERVATIONS"

    assert metadata["measurement_unit_verified"] is False

    assert metadata["production_approval"] is False


def test_configuration_files_generated(tmp_path):

    result = generate_hollin_hill_configuration(tmp_path)

    assert result["registered_sensors"] == 5

    for name in (
        "sensor_registry.json",
        "moisture_mapping.json",
        "research_metadata.json",
    ):
        path = tmp_path / name

        assert path.is_file()

        json.loads(path.read_text(encoding="utf-8"))


def test_replay_uses_exact_targets():

    config = build_hollin_hill_replay_config()

    assert config.target_alignment_policy == "EXACT"

    assert config.target_tolerance_seconds == 0


def test_replay_candidate_horizons():

    config = build_hollin_hill_replay_config()

    assert config.candidate_horizons_seconds == (
        1800,
        3600,
        10800,
        21600,
        43200,
        86400,
    )


def test_replay_stride_configurable():

    config = build_hollin_hill_replay_config(origin_stride_seconds=1800)

    assert config.origin_stride_seconds == 1800


def test_total_ingested_measurements(ingested):

    assert ingested.ingestion.total_observations == 15


def test_missing_measurement_preserved(ingested):

    assert ingested.ingestion.missing_count == 1

    assert ingested.ingestion.observed_count == 14


def test_no_extra_measurement_scaling(ingested):

    observation = next(
        item
        for item in ingested.ingestion.observations
        if (
            item.sensor_instance_id == "HH-SM-01"
            and item.observed_at.minute == 0
            and item.observed_at.hour == 0
        )
    )

    assert observation.normalized_value == (pytest.approx(0.25))


def test_external_source_preserved(ingested):

    assert all(
        observation.source_origin == SourceOrigin.EXTERNAL
        for observation in ingested.ingestion.observations
    )


def test_historical_replay_created(ingested):

    snapshot = ingested.replay.snapshot(
        datetime(
            2021,
            1,
            1,
            1,
            0,
            tzinfo=UTC,
        )
    )

    assert len(snapshot.histories) == 5

    assert snapshot.total_points == 15

    assert snapshot.eligible_points == 14


def test_future_measurements_excluded(ingested):

    snapshot = ingested.replay.snapshot(
        datetime(
            2021,
            1,
            1,
            0,
            30,
            tzinfo=UTC,
        )
    )

    assert snapshot.total_points == 10


def test_wrong_source_checksum_rejected(source):

    with pytest.raises(
        ValueError,
        match="checksum mismatch",
    ):
        ingest_hollin_hill_moisture(
            source,
            imported_at=datetime(
                2026,
                12,
                16,
                tzinfo=UTC,
            ),
            expected_source_sha256="0" * 64,
        )


def test_invalid_checksum_format(source):

    with pytest.raises(
        ValueError,
        match="SHA-256",
    ):
        ingest_hollin_hill_moisture(
            source,
            expected_source_sha256="invalid",
        )


def test_ingestion_summary(ingested):

    summary = ingested.summary()

    assert len(summary["sensor_counts"]) == 5

    assert summary["sensor_counts"]["HH-SM-04"]["unavailable"] == 1

    json.dumps(
        summary,
        allow_nan=False,
    )


def test_production_approval_disabled(ingested):

    assert ingested.production_approval is False
