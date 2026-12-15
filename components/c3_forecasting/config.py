"""Configuration management for GeoNex C3."""

import json
import re
from pathlib import Path

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_validator,
)

DEFAULT_SCHEMA_PATH = Path(__file__).resolve().parent / "golden_schema.json"


REQUIRED_COLUMNS = {
    "event_id",
    "schema_version",
    "component",
    "event_type",
    "zone_id",
    "device_id",
    "source_observation_id",
    "source_origin",
    "correlation_id",
    "stored_at",
    "occurred_at",
    "payload",
}


REQUIRED_PAYLOAD_FIELDS = {
    "golden_observation_id",
    "sensor_instance_id",
    "observed_at",
    "available_at",
    "value",
    "unit",
    "recovery_provenance",
    "trust_label",
    "credibility_label",
    "quality_score",
    "is_estimated",
    "c4_assessment_id",
    "c1_assessment_id",
    "c2_recovery_event_id",
}


def validate_identifier(value: str) -> str:
    """Validate a database table or column identifier."""

    pattern = r"[A-Za-z_][A-Za-z0-9_]*"

    if not re.fullmatch(pattern, value):
        raise ValueError(f"Invalid database identifier: {value!r}")

    return value


class GoldenFilters(BaseModel):
    """Expected Golden DB event identifiers."""

    model_config = ConfigDict(extra="forbid")

    component: str = Field(min_length=1)
    event_type: str = Field(min_length=1)


class GoldenSchemaConfig(BaseModel):
    """Validated Golden DB schema configuration."""

    model_config = ConfigDict(extra="forbid")

    mapping_version: str = Field(min_length=1)

    table_name: str

    database_schema: str | None = None

    supported_schema_versions: list[str] = Field(min_length=1)

    filters: GoldenFilters

    columns: dict[str, str]

    payload_fields: dict[str, str]

    @field_validator("table_name", "database_schema")
    @classmethod
    def validate_table_name(
        cls,
        value: str | None,
    ) -> str | None:

        if value is not None:
            return validate_identifier(value)

        return value

    @field_validator("columns")
    @classmethod
    def validate_columns(
        cls,
        columns: dict[str, str],
    ) -> dict[str, str]:

        missing = REQUIRED_COLUMNS - columns.keys()
        unknown = columns.keys() - REQUIRED_COLUMNS

        if missing:
            raise ValueError(f"Missing column mappings: {sorted(missing)}")

        if unknown:
            raise ValueError(f"Unknown column mappings: {sorted(unknown)}")

        for physical_name in columns.values():
            validate_identifier(physical_name)

        if len(set(columns.values())) != len(columns):
            raise ValueError("Duplicate physical column mappings")

        return columns

    @field_validator("payload_fields")
    @classmethod
    def validate_payload_fields(
        cls,
        fields: dict[str, str],
    ) -> dict[str, str]:

        missing = REQUIRED_PAYLOAD_FIELDS - fields.keys()
        unknown = fields.keys() - REQUIRED_PAYLOAD_FIELDS

        if missing:
            raise ValueError(f"Missing payload mappings: {sorted(missing)}")

        if unknown:
            raise ValueError(f"Unknown payload mappings: {sorted(unknown)}")

        if any(not name.strip() for name in fields.values()):
            raise ValueError("Payload field names cannot be empty")

        if len(set(fields.values())) != len(fields):
            raise ValueError("Duplicate JSON payload mappings")

        return fields


def load_golden_schema(
    path: str | Path | None = None,
) -> GoldenSchemaConfig:
    """Load and validate the Golden DB mapping."""

    config_path = Path(path) if path is not None else DEFAULT_SCHEMA_PATH

    if not config_path.is_file():
        raise FileNotFoundError(f"Golden DB configuration not found: {config_path}")

    with config_path.open(
        mode="r",
        encoding="utf-8",
    ) as file:
        raw_config = json.load(file)

    return GoldenSchemaConfig.model_validate(raw_config)
