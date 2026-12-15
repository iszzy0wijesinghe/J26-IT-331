"""Tests for GeoNex C3 Golden Timeline reading."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from components.c3_forecasting.config import (
    GoldenSchemaConfig,
    load_golden_schema,
)
from components.c3_forecasting.golden_reader import (
    GoldenRowParser,
)
from shared.enums import SourceOrigin

AS_OF = datetime(
    2026,
    12,
    15,
    10,
    0,
    tzinfo=UTC,
)


@pytest.fixture
def valid_row():

    return {
        "event_id": "G:golden-001",
        "schema_version": "1.0",
        "component": "GOLDEN",
        "event_type": "OBSERVATION",
        "zone_id": "Z01",
        "device_id": "DEVICE-001",
        "observation_id": "OBS-001",
        "source_origin": "PHYSICAL_DEMO",
        "correlation_id": "CORR-001",
        "occurred_at": datetime(
            2026,
            12,
            15,
            9,
            31,
            tzinfo=UTC,
        ),
        "stored_at": datetime(
            2026,
            12,
            15,
            9,
            32,
            tzinfo=UTC,
        ),
        "payload": {
            "golden_observation_id": "golden-001",
            "sensor_instance_id": "SM-001",
            "observed_at": "2026-12-15T09:30:00Z",
            "available_at": "2026-12-15T09:31:00Z",
            "value": 0.65,
            "unit": "fraction",
            "recovery_provenance": "DIRECT",
            "trust_label": "TRUSTED",
            "credibility_label": "CLEAN",
            "quality_score": 0.95,
            "is_estimated": False,
            "c4_assessment_id": "C4-001",
            "c1_assessment_id": "C1-001",
            "c2_recovery_event_id": None,
        },
    }


def test_valid_golden_record(valid_row):

    record = GoldenRowParser().parse(valid_row)

    assert record.event_id == "G:golden-001"
    assert record.observation.value == 0.65
    assert record.observation.zone_id == "Z01"
    assert record.is_eligible

    assert record.source_origin == SourceOrigin.PHYSICAL_DEMO


def test_valid_environmental_event(valid_row):

    valid_row["payload"]["credibility_label"] = "VALID_EVENT"

    record = GoldenRowParser().parse(valid_row)

    assert record.is_eligible


def test_untrusted_record(valid_row):

    valid_row["payload"]["trust_label"] = "UNTRUSTED"

    record = GoldenRowParser().parse(valid_row)

    assert not record.is_eligible


def test_anomalous_record(valid_row):

    valid_row["payload"]["credibility_label"] = "ANOMALY"

    record = GoldenRowParser().parse(valid_row)

    assert not record.is_eligible


def test_backup_record(valid_row):

    valid_row["payload"]["recovery_provenance"] = "BACKUP"

    valid_row["payload"]["c2_recovery_event_id"] = "C2-RECOVERY-001"

    record = GoldenRowParser().parse(valid_row)

    assert record.is_eligible
    assert record.observation.c2_recovery_event_id == "C2-RECOVERY-001"


def test_estimated_record(valid_row):

    valid_row["payload"]["recovery_provenance"] = "FUSED"
    valid_row["payload"]["is_estimated"] = True

    valid_row["payload"]["c2_recovery_event_id"] = "C2-RECOVERY-001"

    record = GoldenRowParser().parse(valid_row)

    assert not record.is_eligible


def test_future_observation(valid_row):

    valid_row["payload"]["observed_at"] = "2026-12-15T10:30:00Z"

    valid_row["payload"]["available_at"] = "2026-12-15T10:31:00Z"

    valid_row["stored_at"] = datetime(
        2026,
        12,
        15,
        10,
        32,
        tzinfo=UTC,
    )

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.records) == 0


def test_late_arriving_observation(valid_row):

    valid_row["payload"]["available_at"] = "2026-12-15T10:15:00Z"

    valid_row["stored_at"] = datetime(
        2026,
        12,
        15,
        10,
        16,
        tzinfo=UTC,
    )

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.records) == 0


def test_late_persistence(valid_row):

    valid_row["stored_at"] = datetime(
        2026,
        12,
        15,
        10,
        5,
        tzinfo=UTC,
    )

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.records) == 0


def test_null_measurement(valid_row):

    valid_row["payload"]["value"] = None

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.records) == 0
    assert len(result.rejected_records) == 1


def test_non_finite_measurement(valid_row):

    valid_row["payload"]["value"] = float("nan")

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.rejected_records) == 1


def test_duplicate_event(valid_row):

    result = GoldenRowParser().parse_many(
        [
            valid_row,
            deepcopy(valid_row),
        ],
        as_of=AS_OF,
    )

    assert len(result.records) == 1


def test_multiple_zones(valid_row):

    second_row = deepcopy(valid_row)

    second_row["event_id"] = "G:golden-002"
    second_row["zone_id"] = "Z02"

    second_row["payload"]["golden_observation_id"] = "golden-002"

    result = GoldenRowParser().parse_many(
        [
            valid_row,
            second_row,
        ],
        as_of=AS_OF,
    )

    zones = {record.observation.zone_id for record in result.records}

    assert zones == {"Z01", "Z02"}


def test_sensor_filter(valid_row):

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
        sensor_instance_ids=["SM-999"],
    )

    assert len(result.records) == 0


def test_renamed_database_column(valid_row):

    config_data = load_golden_schema().model_dump()

    config_data["columns"]["zone_id"] = "location_zone_id"

    valid_row["location_zone_id"] = valid_row.pop("zone_id")

    config = GoldenSchemaConfig.model_validate(config_data)

    record = GoldenRowParser(config).parse(valid_row)

    assert record.observation.zone_id == "Z01"


def test_renamed_payload_field(valid_row):

    config_data = load_golden_schema().model_dump()

    config_data["payload_fields"]["value"] = "sensor_reading"

    valid_row["payload"]["sensor_reading"] = valid_row["payload"].pop("value")

    config = GoldenSchemaConfig.model_validate(config_data)

    record = GoldenRowParser(config).parse(valid_row)

    assert record.observation.value == 0.65


def test_unsupported_schema_version(valid_row):

    valid_row["schema_version"] = "99.0"

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.rejected_records) == 1


def test_invalid_timestamp(valid_row):

    valid_row["payload"]["observed_at"] = "invalid"

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.rejected_records) == 1


def test_empty_results():

    result = GoldenRowParser().parse_many(
        [],
        as_of=AS_OF,
    )

    assert result.total_records == 0


def test_source_origin_preserved(valid_row):

    valid_row["source_origin"] = "SYNTHETIC"

    record = GoldenRowParser().parse(valid_row)

    assert record.source_origin == SourceOrigin.SYNTHETIC


def test_naive_forecast_time(valid_row):

    with pytest.raises(ValueError):
        GoldenRowParser().parse_many(
            [valid_row],
            as_of=datetime(2026, 12, 15, 10, 0),
        )


def test_observation_time_range(valid_row):

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
        start_time=datetime(
            2026,
            12,
            15,
            9,
            45,
            tzinfo=UTC,
        ),
    )

    assert len(result.records) == 0


def test_degraded_record_separation(valid_row):

    valid_row["payload"]["credibility_label"] = "ANOMALY"

    result = GoldenRowParser().parse_many(
        [valid_row],
        as_of=AS_OF,
    )

    assert len(result.records) == 1
    assert len(result.eligible_records) == 0
    assert len(result.degraded_records) == 1
