"""Tests for the GeoNex C3 Golden DB configuration."""

import json

import pytest
from pydantic import ValidationError

from components.c3_forecasting.config import (
    GoldenSchemaConfig,
    load_golden_schema,
)


def test_load_default_configuration():

    config = load_golden_schema()

    assert config.table_name == "component_evidence_events"
    assert config.mapping_version == "1.0"
    assert config.filters.component == "GOLDEN"
    assert config.filters.event_type == "OBSERVATION"


def test_renamed_database_column():

    data = load_golden_schema().model_dump()

    data["columns"]["zone_id"] = "location_zone_id"

    config = GoldenSchemaConfig.model_validate(data)

    assert config.columns["zone_id"] == "location_zone_id"


def test_renamed_payload_field():

    data = load_golden_schema().model_dump()

    data["payload_fields"]["value"] = "sensor_reading"

    config = GoldenSchemaConfig.model_validate(data)

    assert config.payload_fields["value"] == "sensor_reading"


def test_missing_required_column():

    data = load_golden_schema().model_dump()

    del data["columns"]["zone_id"]

    with pytest.raises(ValidationError):
        GoldenSchemaConfig.model_validate(data)


def test_missing_required_payload_field():

    data = load_golden_schema().model_dump()

    del data["payload_fields"]["observed_at"]

    with pytest.raises(ValidationError):
        GoldenSchemaConfig.model_validate(data)


def test_invalid_table_identifier():

    data = load_golden_schema().model_dump()

    data["table_name"] = "invalid table;"

    with pytest.raises(ValidationError):
        GoldenSchemaConfig.model_validate(data)


def test_invalid_column_identifier():

    data = load_golden_schema().model_dump()

    data["columns"]["zone_id"] = "invalid column;"

    with pytest.raises(ValidationError):
        GoldenSchemaConfig.model_validate(data)


def test_duplicate_column_mapping():

    data = load_golden_schema().model_dump()

    data["columns"]["zone_id"] = "device_id"

    with pytest.raises(ValidationError):
        GoldenSchemaConfig.model_validate(data)


def test_duplicate_payload_mapping():

    data = load_golden_schema().model_dump()

    data["payload_fields"]["value"] = "unit"

    with pytest.raises(ValidationError):
        GoldenSchemaConfig.model_validate(data)


def test_custom_configuration_file(tmp_path):

    data = load_golden_schema().model_dump()

    data["table_name"] = "custom_golden_events"

    config_path = tmp_path / "custom_schema.json"

    config_path.write_text(
        json.dumps(data),
        encoding="utf-8",
    )

    config = load_golden_schema(config_path)

    assert config.table_name == "custom_golden_events"


def test_missing_configuration_file(tmp_path):

    missing_path = tmp_path / "missing.json"

    with pytest.raises(FileNotFoundError):
        load_golden_schema(missing_path)
