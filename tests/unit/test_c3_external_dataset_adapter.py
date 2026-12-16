"""Tests for GeoNex C3 external historical ingestion."""

from datetime import UTC, datetime

import pytest
from pydantic import ValidationError

from components.c3_forecasting.external_dataset_adapter import (
    ExternalDatasetAdapter,
    parse_external_timestamp,
)
from components.c3_forecasting.external_dataset_config import (
    ExternalDatasetConfig,
)
from components.c3_forecasting.external_evidence import (
    ExternalMeasurementStatus,
)
from components.c3_forecasting.sensor_registry import (
    SensorRegistry,
    SensorRegistryConfig,
    load_sensor_registry,
)
from shared.enums import SourceOrigin

IMPORT_TIME = datetime(
    2026,
    12,
    16,
    tzinfo=UTC,
)


def make_registry():

    data = load_sensor_registry().model_dump()

    data["sensors"] = [
        {
            "zone_id": "EXT-TEST-Z01",
            "sensor_instance_id": "EXT-SM-001",
            "device_id": "EXT-STATION-001",
            "family": "soil_moisture",
            "input_unit": "%",
            "calibration_version": "test-v1",
        },
        {
            "zone_id": "EXT-TEST-Z01",
            "sensor_instance_id": "EXT-RAIN-001",
            "device_id": "EXT-STATION-001",
            "family": "rainfall_intensity",
            "input_unit": "mm/h",
            "calibration_version": "test-v1",
        },
    ]

    return SensorRegistry(SensorRegistryConfig.model_validate(data))


def make_config(**overrides):

    data = {
        "mapping_version": "1.0.0",
        "dataset_id": "EXTERNAL-TEST-001",
        "dataset_name": ("Artificial external adapter test fixture"),
        "source_reference": "TEST_FIXTURE",
        "timestamp_column": "timestamp",
        "timestamp_format": "%Y-%m-%d %H:%M:%S",
        "source_timezone": "UTC",
        "sensors": [
            {
                "value_column": "moisture",
                "zone_id": "EXT-TEST-Z01",
                "sensor_instance_id": "EXT-SM-001",
                "device_id": "EXT-STATION-001",
                "input_unit": "%",
            },
            {
                "value_column": "rainfall",
                "zone_id": "EXT-TEST-Z01",
                "sensor_instance_id": "EXT-RAIN-001",
                "device_id": "EXT-STATION-001",
                "input_unit": "mm/h",
            },
        ],
    }

    data.update(overrides)

    return ExternalDatasetConfig.model_validate(data)


def ingest(
    tmp_path,
    content,
    *,
    config=None,
    registry=None,
):

    path = tmp_path / "historical.csv"

    path.write_text(
        content,
        encoding="utf-8",
    )

    adapter = ExternalDatasetAdapter(
        registry=(make_registry() if registry is None else registry),
        config=(make_config() if config is None else config),
    )

    return adapter.ingest(
        path,
        imported_at=IMPORT_TIME,
    )


def sample_csv():

    return (
        "timestamp,moisture,rainfall\n"
        "2025-01-01 08:00:00,45,5\n"
        "2025-01-01 08:15:00,50,10\n"
        "2025-01-01 08:30:00,58,20\n"
    )


def test_valid_configuration():

    config = make_config()

    assert len(config.sensors) == 2

    assert config.source_origin == "EXTERNAL"


def test_invalid_timezone():

    with pytest.raises(ValidationError):
        make_config(source_timezone="INVALID_ZONE")


def test_empty_sensor_mapping():

    with pytest.raises(ValidationError):
        make_config(sensors=[])


def test_external_source_cannot_be_physical():

    with pytest.raises(ValidationError):
        make_config(source_origin="PHYSICAL_DEMO")


def test_valid_csv_ingestion(tmp_path):

    result = ingest(
        tmp_path,
        sample_csv(),
    )

    assert result.total_source_rows == 3

    assert result.total_observations == 6

    assert result.observed_count == 6

    assert result.total_issues == 0


def test_soil_moisture_normalization(tmp_path):

    result = ingest(
        tmp_path,
        sample_csv(),
    )

    moisture = [
        item.normalized_value for item in result.observations if item.family == "soil_moisture"
    ]

    assert moisture == pytest.approx([0.45, 0.50, 0.58])


def test_multiple_sensor_families(tmp_path):

    result = ingest(
        tmp_path,
        sample_csv(),
    )

    families = {item.family for item in result.observations}

    assert families == {
        "soil_moisture",
        "rainfall_intensity",
    }


def test_missing_measurement(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 08:00:00,NA,5\n",
    )

    assert result.missing_count == 1

    assert result.observed_count == 1


def test_zero_rainfall_is_valid(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 08:00:00,45,0\n",
    )

    rainfall = next(item for item in result.observations if item.family == "rainfall_intensity")

    assert rainfall.normalized_value == 0.0

    assert rainfall.is_eligible_for_research


def test_invalid_measurement_range(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 08:00:00,150,5\n",
    )

    assert result.invalid_count == 1

    assert result.total_issues == 1


def test_invalid_numeric_measurement(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 08:00:00,abc,5\n",
    )

    assert result.invalid_count == 1


def test_infinite_measurement(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 08:00:00,inf,5\n",
    )

    assert result.invalid_count == 1


def test_invalid_timestamp(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\ninvalid-date,45,5\n",
    )

    assert result.total_observations == 0

    assert result.total_issues == 1


def test_future_timestamp(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2030-01-01 08:00:00,45,5\n",
    )

    assert result.total_observations == 0

    assert result.total_issues == 1


def test_missing_required_column(tmp_path):

    with pytest.raises(
        ValueError,
        match="Missing required CSV columns",
    ):
        ingest(
            tmp_path,
            "timestamp,moisture\n2025-01-01 08:00:00,45\n",
        )


def test_duplicate_csv_header(tmp_path):

    with pytest.raises(
        ValueError,
        match="Duplicate CSV column",
    ):
        ingest(
            tmp_path,
            "timestamp,moisture,moisture,rainfall\n2025-01-01 08:00:00,45,46,5\n",
        )


def test_malformed_csv_record(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 08:00:00,45\n",
    )

    assert result.total_observations == 0

    assert result.total_issues == 1


def test_duplicate_timestamp_quarantined(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 08:00:00,45,5\n2025-01-01 08:00:00,70,10\n",
    )

    assert result.conflict_count == 4

    assert result.observed_count == 0

    assert all(item.status == ExternalMeasurementStatus.CONFLICT for item in result.observations)


def test_chronological_order(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n2025-01-01 09:00:00,60,5\n2025-01-01 08:00:00,45,5\n",
    )

    times = [item.observed_at for item in result.observations]

    assert times == sorted(times)


def test_source_provenance(tmp_path):

    result = ingest(
        tmp_path,
        sample_csv(),
    )

    assert result.source_origin == SourceOrigin.EXTERNAL

    for item in result.observations:
        assert item.source_reference == "TEST_FIXTURE"

        assert item.imported_at == IMPORT_TIME

        assert item.observed_at < item.imported_at

        assert len(item.source_file_sha256) == 64

        assert not hasattr(
            item,
            "c4_assessment_id",
        )


def test_deterministic_observation_identity(tmp_path):

    first = ingest(
        tmp_path,
        sample_csv(),
    )

    second = ingest(
        tmp_path,
        sample_csv(),
    )

    assert [item.observation_id for item in first.observations] == [
        item.observation_id for item in second.observations
    ]


def test_mapping_change_changes_identity(tmp_path):

    first = ingest(
        tmp_path,
        sample_csv(),
    )

    second = ingest(
        tmp_path,
        sample_csv(),
        config=make_config(mapping_version="2.0.0"),
    )

    assert first.observations[0].observation_id != second.observations[0].observation_id


def test_timezone_conversion():

    timestamp = parse_external_timestamp(
        "2025-01-01 08:00:00",
        "%Y-%m-%d %H:%M:%S",
        "Asia/Colombo",
    )

    assert timestamp == datetime(
        2025,
        1,
        1,
        2,
        30,
        tzinfo=UTC,
    )


def test_explicit_timestamp_offset():

    timestamp = parse_external_timestamp(
        "2025-01-01 08:00:00+05:30",
        "%Y-%m-%d %H:%M:%S%z",
        "UTC",
    )

    assert timestamp == datetime(
        2025,
        1,
        1,
        2,
        30,
        tzinfo=UTC,
    )


def test_ambiguous_local_timestamp():

    with pytest.raises(
        ValueError,
        match="Ambiguous",
    ):
        parse_external_timestamp(
            "2025-10-26 01:30:00",
            "%Y-%m-%d %H:%M:%S",
            "Europe/London",
        )


def test_nonexistent_local_timestamp():

    with pytest.raises(
        ValueError,
        match="Nonexistent",
    ):
        parse_external_timestamp(
            "2025-03-30 01:30:00",
            "%Y-%m-%d %H:%M:%S",
            "Europe/London",
        )


def test_row_limit(tmp_path):

    with pytest.raises(
        ValueError,
        match="row limit",
    ):
        ingest(
            tmp_path,
            sample_csv(),
            config=make_config(maximum_rows=2),
        )


def test_file_size_limit(tmp_path):

    with pytest.raises(
        ValueError,
        match="file size limit",
    ):
        ingest(
            tmp_path,
            sample_csv(),
            config=make_config(maximum_file_bytes=10),
        )


def test_empty_dataset(tmp_path):

    result = ingest(
        tmp_path,
        "timestamp,moisture,rainfall\n",
    )

    assert result.total_observations == 0

    assert result.total_source_rows == 0


def test_summary(tmp_path):

    result = ingest(
        tmp_path,
        sample_csv(),
    )

    summary = result.summary()

    assert summary["total_observations"] == 6

    assert summary["source_origin"] == "EXTERNAL"

    assert summary["production_approval"] is False

    assert len(summary["mapping_sha256"]) == 64

    assert len(summary["registry_sha256"]) == 64
